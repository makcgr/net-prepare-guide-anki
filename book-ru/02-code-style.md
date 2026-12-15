<!-- src-sha256: 2bb8e8a27b08 -->
# 02. Стиль кода и именование в стиле Smartcat

## Почему эта глава важна

Вопросы по стилю кода на собеседовании кажутся простыми. Но это не так. Хороший интервьюер не спрашивает «что такое
PascalCase». Он показывает тебе десять строк кода и ждет. Он хочет увидеть, заметишь ли ты
магическое число, исключение, используемое как возвращаемое значение, или модель базы данных, которая одновременно является ответом API.
В реальной работе замечания по стилю на ревью — это то, чего проще всего избежать, но при этом они встречаются
чаще всего. Когда стиль предсказуем, ревьюеры фокусируют внимание на корректности.
В этой главе собраны правила и объяснения к каждому из них, чтобы ты мог их аргументировать.

## Чему ты научишься

- Называть типы, члены классов, папки, индексы и enum так, как этого ждут ревьюеры Smartcat.
- Писать модель документа MongoDB, DTO и класс конфигурации по внутренним паттернам компании, и объяснять, почему
  эти три вещи отличаются.
- Сортировать члены в классе и выбирать между конструктором, `required` + `init` и методами.
- Разбираться в цепочке инструментов: `.editorconfig`, Roslyn-анализаторах, `TreatWarningsAsErrors`, nullable
  reference types.
- Распознавать правила ревью D1–D28 (магические числа, мертвый код, `IConfiguration`, исключения как
  результат успеха, именование асинхронных методов и другие) в диффе и исправлять их.
- Отличать конвенции компании от общих правил .NET и говорить «это зависит от репозитория», имея на руках доказательства.

---

## 1. Откуда берутся правила стиля (и кто побеждает)

Существует три уровня. Знай их, потому что они не всегда согласуются друг с другом.

| Уровень | Источник | Кто контролирует |
|---|---|---|
| General .NET | .NET Runtime coding style, Framework Design Guidelines | привычка, анализаторы |
| Репозиторий | `.editorconfig`, `Directory.Build.props` | IDE, `dotnet build`, `dotnet format` |
| Командное ревью | правила ревью (серии D-, A-, T-), память ревьюера | люди и AI-боты на ревью |

**Правило для конфликтов:** `.editorconfig` репозитория побеждает общие гайдлайны, а
преобладающий паттерн в редактируемом файле побеждает твои личные вкусы. Единообразие внутри одной
кодовой базы важнее, чем «правильность» любого отдельного правила.

В Smartcat: монолит (`smartcat/`), PTS (`project-tasks-service/`) и новый AI-сервис
(`smartcat-ai-agents/`) имеют **разные** файлы `.editorconfig`. Два заметных отличия:

| Правило | Монолит / PTS | smartcat-ai-agents |
|---|---|---|
| Регистр приватных методов | `camelCase` (`processDocument()`) | `PascalCase` для всех методов (правило D20) |
| Суффикс `Async` | почти никогда (в модуле PTS: 0 из ~230 публичных методов возвращающих `Task`) | да (правило D15, ~670 методов) |
| Nullable | монолит: `#nullable enable` в каждом файле; PTS: глобально `Nullable=enable` | глобально `Nullable=enable` |
| Имена тестов | `Should_x_when_y` | `Should_x_when_y` или `Method_Scenario_Expected` |

Совет: перед первым commit в новый репозиторий открой `.editorconfig` и `Directory.Build.props`.
Это займет две минуты и сэкономит целый раунд ревью.

Взгляд интервьюера: «Твоя команда и гайдлайны .NET расходятся в регистре приватных методов. Что ты
сделаешь?» Сильный ответ: следовать правилам репозитория, потому что их контролируют инструменты и ревьюеры; поднять
вопрос о разногласиях один раз на обсуждении с командой, а не в каждом MR.

---
## 2. Соглашения об именовании

### 2.1 Базовая таблица

| Элемент | Стиль | Пример |
|---|---|---|
| Пространство имен | `Smartcat.{Solution}.{Project}.{Folder}` | `Smartcat.ImageService.Module.Services` |
| Класс, публичный метод, свойство | PascalCase | `ThingService`, `ProcessDocument` |
| **Приватный метод** (монолит, PTS) | **camelCase** | `private void processDocument()` |
| Приватное поле | `_camelCase` | `_documentService` |
| Приватная константа, private static readonly | `_camelCase` | `_maxRetry`, `_retention` |
| Аббревиатуры | относись как к обычному слову | `LqaError`, `_lqaErrors` (а не `LQAError`) |

**Почему приватные методы в camelCase?** В монолите это сразу делает область видимости очевидной прямо в месте вызова.
Когда ты читаешь `validateScope(x)`, ты знаешь, что метод приватный для этого класса. Тебе не нужно скроллить или нажимать "go to definition", чтобы убедиться, что его изменение не сломает другой класс. Общие гайдлайны .NET требуют PascalCase для всех методов. Smartcat предпочел читаемость области видимости общему правилу, и это зафиксировано в `.editorconfig`:

```ini
# smartcat/.editorconfig (excerpt)
dotnet_naming_rule.private_method_should_be_camel_case.symbols = private_method
dotnet_naming_rule.private_method_should_be_camel_case.style = camel_case
dotnet_naming_rule.private_constants_rule.style = begins_with_underscore_camelcase
```

**Почему `_camelCase` для приватных констант?** Идея та же: подчеркивание означает "приватное состояние этого класса", а приватная константа — это тоже приватное состояние. Правило D13 ругается на `private const int MaxRetries` и `private static readonly TimeSpan DefaultTimeout`.

Частая ошибка: предполагать, что каждое репо следует этому правилу. В PTS ты найдешь
`private const string CollectionName = "PendingScopeVolume";`
(`project-tasks-service/src/ProjectTasks.Module/DAL/PendingScopeVolumeRepository.cs`) по соседству с
`private static readonly TimeSpan _retention`. Строгость анализатора стоит как `suggestion`, поэтому старый код дрейфует. Не копируй этот дрейф в новый код и не "чини" его в не связанном с этим merge request.

**Почему аббревиатуры пишутся как обычные слова?** `LQAErrorsDTO` сложно читать и разбивать на слова. `LqaErrorsDto` читается как три слова. Это также делает форму camelCase очевидной: `_lqaErrors`.

**В Smartcat:** старый код монолита использует пространства имен `AbbyyLS.SmartCAT.*` (история компании). Новые проекты используют `Smartcat.{Solution}.{Project}.{Folder}`. Не переименовывай старые пространства имен. Это ломает сериализованные имена типов и создает огромный diff без какой-либо пользы для продукта.

### 2.2 Папки и классы: папка во множественном числе, класс в единственном

```
Services/
  ThingService.cs
Repositories/
  ThingRepository.cs
Mappers/
  ThingMapper.cs
```

Почему: папка — это коллекция ("сервисы"), класс — это одна сущность ("сервис"). Это совпадает с тем, как читаются пространства имен: `Smartcat.ImageService.Module.Services.ThingService`.

### 2.3 Лямбды: `_` только когда параметр не используется

```csharp
// BAD: подчеркивание для параметра, который используется
var total = projectCosts.Sum(_ => _.Amount);

// GOOD: осмысленное короткое имя
var total = projectCosts.Sum(cost => cost.Amount);

// OK: подчеркивание, потому что параметр игнорируется
var all = items.Where(_ => true);
```

Почему: в C# `_` читается как "discard" (отбрасывание). Использование его как реальной переменной лжет читателю. Правило D21 добавляет: в лямбде с телом из двух или более строк, которая затрагивает несколько членов, используй имя, соответствующее типу (`agent => ...`, `permission => ...`), а не `x`. Одиночные буквы вполне ок для однострочников вроде `x => x.Id`.

### 2.4 Имя говорит о том, что делает код (D4, D22, D24)

| Имя | Должно означать |
|---|---|
| `XMapper` | чистый `Map(Source) -> Target`, без сайд-эффектов |
| `XBuilder` | мутируемая конфигурация, затем `Build()` возвращает `X` |
| `XFactory` | создает экземпляры `X` на основе параметров |
| `TryAuthenticate` | проверяет подлинность. Если возвращает токен, назови `TryResolveAccessTokenAsync` |

```csharp
// BAD (D4): "Factory", которая только маппит, и намеренно никогда ничего нового не создает
public sealed class InvoiceFactory
{
	public InvoiceDto Create(Invoice invoice) => new() { Id = invoice.Id, Total = invoice.Total };
}

// GOOD
public sealed class InvoiceMapper
{
	public InvoiceDto Map(Invoice invoice) => new() { Id = invoice.Id, Total = invoice.Total };
}
```

Почему: читатель использует имя, чтобы угадать поведение. "Mapper" с записью в базу внутри — это ловушка: кто-то вызовет его в цикле для экрана превью и случайно запишет данные.

D24 (инструменты ИИ): выходные записи от нескольких инструментов, у которых у всех есть `Id` и `Name`, путают консьюмера (здесь — LLM). Добавляй префикс с доменом: `CustomTemplateId`, `CustomTemplateName`.

### 2.5 Один термин на концепцию (D17, D19)

```csharp
// BAD (D17): два имени для одной и той же концепции в одном файле
Task<Agent> GetByTag(string tag);
Task Delete(string code);   // "code" — это то же самое значение, что и "tag"

// GOOD
Task<Agent> GetByTag(string tag);
Task DeleteByTag(string tag);
```

D19 — это то же самое правило для известного дрейфа в Smartcat: **Account против Workspace**. Исторически монолит называет workspace как "account" (`AccountId`). Более новые API говорят `Workspace`. Внутри нового кода выбирай тот термин, который использует окружающий новый код. Не смешивай параметры `accountId` и `workspaceId`, когда существует только одна реальная граница. Смешанные термины заставляют читателей задаваться вопросом: "это две разные вещи?", и иногда это так, поэтому такой вопрос обходится дорого.

Пример из монолита: у `ApplyProjectTtsModelTask` есть `AccountId` с комментарием "Account ID (workspace)" (`smartcat/Features/Cat/Core.Contract/DocumentProcessing/TaskEntities/ApplyProjectTtsModelTask.cs`). Комментарий существует, потому что термин неоднозначен.

---

## 3. Перечисления

```csharp
// "Document status is Draft" читается как предложение
public enum DocumentStatus
{
	Draft,
	Processing,
	Completed,
	Failed
}

// Flags: имя во множественном числе или суффикс Flags, явный None = 0, комбинации через побитовое ИЛИ
[Flags]
public enum DocumentOptions
{
	None = 0,
	ReadOnly = 1,
	Hidden = 2,
	ReadOnlyAndHidden = ReadOnly | Hidden
}
```

Правила и почему так:

- **Суффиксы `Status`, `Type`, `Mode`, `State`, `Style`, и никогда `Enum`.** `DocumentStatusEnum` добавляет слово, о котором тебе и так говорит система типов.
- **"Имя + is + значение" формирует предложение.** Если это не так, имя, скорее всего, выбрано неверно.
- **Порядок: алфавитный или семантический** (как порядок жизненного цикла выше). Никогда не случайный.
- **Flags: комбинируй через `|`, а не литералы.** `ReadOnlyAndHidden = 3` молча сломается, когда кто-то поменяет номер у `Hidden`.
- **Статус как значение, а не иерархия классов (A8).** Классы `RunningStatus`, `ActiveStatus` без полей — это замаскированный enum. Вынеси поведение в сервис и сравнивай значения.

Частая ошибка: хранение enum как чисел в MongoDB. Смотри раздел 4.2.

---
## 4. Модели MongoDB

### 4.1 Стандартный паттерн моделей

```csharp
public sealed class MyDocument
{
	[BsonId, BsonRequired]
	public required ObjectId Id { get; init; }

	[BsonElement("accountId"), BsonRequired]
	public required Guid AccountId { get; init; }

	[BsonElement("name"), BsonRequired]
	public required string Name { get; init; }

	[BsonElement("status"), BsonIgnoreIfDefault, BsonRepresentation(BsonType.String)]
	public DocumentStatus Status { get; init; }

	[BsonElement("createdAt"), BsonRequired]
	public required DateTime CreatedAt { get; init; }
}
```

| Элемент | Зачем |
|---|---|
| `sealed` | сохраненная модель — это данные, а не базовый класс. Для наследования в BSON нужны дискриминаторы |
| `required` | компилятор заставляет каждого создателя задавать поле. Никаких наполовину собранных документов |
| `init` | объект неизменяем после создания. Мутации проходят через явные методы обновления |
| `[BsonElement("camelCase")]` | имя в БД фиксировано и не зависит от имени в C# |
| `[BsonRequired]` | десериализация громко падает, если обязательное поле отсутствует |
| `[BsonIgnoreIfDefault]` / `[BsonIgnoreIfNull]` | опциональные поля не тратят место в каждом документе |

**Зачем явно указывать имя `[BsonElement]` для каждого поля?** Потому что у имени в C# и имени в хранилище разный срок жизни. Ты можешь переименовать свойство в один клик. Но ты не можешь в один клик переименовать поле в коллекции на 200 миллионов документов. С явным именем переименование становится безопасным рефакторингом. Реальный пример: в `ApplyProjectTtsModelTask` свойство называется `UserId`, но в хранилище остается имя `initiatedByAccountUserId`. Кто-то переименовал свойство, но сохранил данные.

**Зачем camelCase в базе данных?** Для консистентности с JSON и остальными хранимыми данными, а еще потому, что миграции и индексы ссылаются на хранимое имя. Известный BLOCKER на ревью: миграция строит индекс по `"AccountId"` (PascalCase), тогда как модель сохраняет `"accountId"`. Индекс создается, он валиден, но ни один запрос его никогда не использует.

Правило D16 (MINOR): класс, замапленный на Mongo, со свойствами `{ get; set; }`. Исправление: `required` + `init`, и используй фабричные методы или методы обновления для изменений.

Старый паттерн, который ты встретишь (и не должен переписывать без причины): конструктор + `private set` + приватный конструктор без параметров для сериализатора:

```csharp
// project-tasks-service/src/ProjectTasks.Module/DAL/Schema/PendingScopeVolume.cs (сокращено)
public sealed class PendingScopeVolume
{
	// ReSharper disable once UnusedMember.Local
	private PendingScopeVolume()
	{
	}

	public PendingScopeVolume(string documentId, Guid stageId /* ... */)
	{
		DocumentId = documentId;
		StageId = stageId;
	}

	[BsonElement("stageId"), BsonRequired]
	public Guid StageId { get; private set; }
}
```

Оба паттерна защищают инвариант «никто не мутирует загруженный документ случайно». Новый делает это с меньшим количеством кода.

### 4.2 Представление Enum и Guid

```csharp
[BsonElement("status"), BsonRequired, BsonRepresentation(BsonType.String)]
public required DocumentStatus Status { get; init; }

[BsonElement("externalId"), BsonRequired]
public required Guid ExternalId { get; init; }
```

**Зачем хранить enums как строки?** Три причины:

1. **Безопасное изменение порядка.** Если enum хранится как int, и кто-то вставит новое значение в середину, каждый сохраненный документ молча поменяет свой смысл. `Failed` станет `Completed`.
2. **Читаемые данные.** Дежурные инженеры читают сырые документы на проде. Для `"status": "Failed"` не нужна таблица соответствий.
3. **Безопасные запросы из других инструментов** (аналитика, ad-hoc скрипты), которые не знают про C# enum.

Цена этому — несколько байт на документ. Это хороший размен.

Реальный пример: `smartcat/Features/Cat/Core.Contract/Projects/DocumentTargetStatusSnapshot.cs` сохраняет `[BsonElement("status"), BsonRequired, BsonRepresentation(BsonType.String)]`.

**Guids:** сохраняй то представление, которое коллекция уже использует. Смешивание представлений в одной коллекции (legacy binary subtype 3 против standard subtype 4) заставляет фильтры `Eq` пропускать документы. Совет: если фильтр по Guid «ничего не находит», но ты видишь документ в каком-то инструменте, первым делом проверь binary subtype.

### 4.3 Раздельные модели для БД, входа API и выхода API

```csharp
// BAD: один класс для всего
public class Document { /* stored, returned, accepted */ }

// GOOD: три класса с тремя причинами для изменений
public sealed class DocumentEntity { /* DB storage */ }
public sealed class CreateDocumentRequest { /* API input */ }
public sealed class DocumentResponse { /* API output */ }
```

Зачем:

- **Безопасность.** Если тип входа API совпадает с типом БД, клиент может задать поля, которые он не должен задавать (`IsAdmin`, `AccountId`). Это называется "mass assignment" (OWASP; см. главу 13 (Безопасный код на .NET)).
- **Независимость изменений.** Добавление внутреннего поля не должно менять публичный контракт, а изменение контракта не должно требовать миграции данных.
- **Разные формы.** Для БД нужны `required` + `init` + атрибуты BSON. А DTO должен быть удобным для сериализатора.

### 4.4 Контракты и DTO

```csharp
// Никаких конструкторов, публичные сеттеры, без атрибутов
public sealed class CreateDocumentRequest
{
	public string Name { get; set; } = string.Empty;
	public Guid AccountId { get; set; }
}
```

Почему тут всё «наоборот» по сравнению с правилами Mongo? DTO пересекает границу процесса. Сериализаторы, model binders и сгенерированные клиенты API лучше всего работают с конструктором без параметров и сеттерами. У DTO нет инвариантов, которые нужно защищать; валидация происходит на границе (валидация модели, валидатор) и в домене. Дефолтное значение `string.Empty` позволяет избежать сюрпризов с `null`, когда клиент пропускает поле.

Исключение: в опубликованных контрактах API (в NuGet-пакетах `*.Contracts` / `*.ApiClient`) ты увидишь `[DataMember(Name = "camelCase")]`. Если он там есть, имя должно быть в camelCase и совпадать с полем в JSON. Неправильный регистр здесь ломает контракт (предупреждение на ревью в бекенд-чеклисте).

### 4.5 Классы конфигов

```csharp
internal sealed class MyServiceConfig
{
	public required string ConnectionString { get; init; }
	public required int MaxRetries { get; init; }
	public int Timeout { get; init; } = 30;
}
```

Зачем: `required` приводит к тому, что отсутствие обязательного ключа роняет сервис на старте (fail fast), а не в 3 часа ночи на первом запросе, которому он понадобится. `init` делает конфиг неизменяемым после байндинга. Значение по умолчанию документирует нормальное значение прямо в коде. `internal` — потому что его читает только этот модуль.

Замечание: байндинг через `IConfiguration.Bind`/`Get<T>` может задавать `required` поля через рефлексию и не падать сам по себе. Валидируй на старте (`ValidateOnStart()`, data annotations или проверка в модуле), если пропущенное значение должно остановить сервис. Настоящий код PTS читает `config.Value.BatchSize!.Value` — nullable значение с `!` — так что в этом коде пропущенный ключ падает во время конструирования.

Смотри раздел 9 про `IOptions<T>` и главу 05 (ASP.NET Core), где описан полный пайплайн конфигов.

---
## 5. Именование индексов

| Тип | Префикс | Пример |
|---|---|---|
| Уникальный | `UDX_` | `UDX_AccountId_Name` |
| Неуникальный | `IDX_` | `IDX_State_UpTime` |
| TTL (конвенция в коде) | `IDX_..._TTL` | `IDX_UpdatedAt_TTL` |

```csharp
// project-tasks-service/src/ProjectTasks.Module/DAL/PendingScopeVolumeRepository.cs
_collection.SafeCreateIndex(
	Builders<PendingScopeVolume>.IndexKeys.Ascending(x => x.UpdatedAt),
	new CreateIndexOptions<PendingScopeVolume>
	{
		Name = "IDX_UpdatedAt_TTL",
		ExpireAfter = _retention,
	});
```

**Зачем нужен префикс?** Ты читаешь имена индексов в выводе `explain()`, в логах медленных запросов и в `listIndexes`. Префикс `UDX_` сразу говорит тебе, что индекс обеспечивает выполнение бизнес-правила. Удаление такого индекса — это не вопрос производительности. Это вопрос целостности данных.

**Зачем перечислять поля в имени?** Порядок полей в составном индексе имеет значение (сначала equality, затем sort, потом range). Имя вроде `IDX_State_UpTime` позволяет ревьюеру проверить этот порядок, не открывая само определение.

**Оставляй существующие имена на `IX_`.** Индекс идентифицируется по его имени. Переименование означает drop + create. На большой коллекции это долгий билд индекса, лишняя нагрузка на primary-узлы и окно, в котором запросы работают без индекса. Переименование не даёт никакой пользы, которая оправдала бы такой риск.

Кто создаёт индекс (прогрев репозитория через `SafeCreateIndex` или миграция через `EnsureIndexAsync`) — это отдельная тема: смотри главу 09 (Модели MongoDB, индексы и безопасные миграции) и правила A24/A25 в главе 12 (Code review).

---

## 6. Порядок членов класса

```csharp
public class MyService
{
	// 1. public: const -> поля -> конструктор/методы -> свойства
	public const string Version = "1.0";
	public MyService(ILogger<MyService> logger, IDocumentService documentService)
	{
		_logger = logger;
		_documentService = documentService;
	}

	public void Process() => processInternal();

	public string Name { get; } = "my-service";

	// 2. internal: const -> поля -> методы -> свойства
	internal void InternalMethod() { }

	// 3. protected: const -> поля -> методы -> свойства
	protected virtual void OnProcess() { }

	// 4. private, первый блок: методы -> свойства
	private void processInternal() { }

	private string InternalName => Name.ToUpperInvariant();

	// 5. private, второй блок: const -> поля (в самом конце)
	private const int _maxRetries = 3;
	private readonly ILogger<MyService> _logger;
	private readonly IDocumentService _documentService;
}
```

**Почему public в начале, а private поля в конце?** Читатель открывает класс, чтобы узнать, что тот умеет. Публичный интерфейс — это контракт. Приватные поля — это детали реализации, поэтому они идут вниз. Это выбор Smartcat; во многих .NET-кодовых базах поля пишут сверху. И снова: подстраивайся под стиль файла.

Замечание к исходнику: в примере скилла для кодстайла написано `public const string _version`. Правило анализатора с подчёркиванием относится к **приватным** константам. Для публичных констант используй PascalCase, как принято в .NET вообще (скорее всего, правило именно такое, а пример — просто опечатка).

Частая ошибка: добавлять новое приватное поле наверх, «потому что IDE его туда поставила». В чеклисте для бекенд-ревью есть пункт `member-ordering`, поэтому на ревью тебе прилетит замечание.

---

## 7. Конструкторы против `required` + `init`

```csharp
// Неизменяемый (Immutable): всё через конструктор
public sealed class Money
{
	public Money(decimal amount, string currency)
	{
		ArgumentOutOfRangeException.ThrowIfNegative(amount);
		Amount = amount;
		Currency = currency;
	}

	public decimal Amount { get; }
	public string Currency { get; }
}

// Изменяемый (Mutable): базовая идентичность через конструктор, остальное через методы
public sealed class DocumentDraft
{
	public DocumentDraft(Guid id)
	{
		Id = id;
	}

	public Guid Id { get; }
	public string? Name { get; private set; }

	public void Rename(string name)
	{
		ArgumentException.ThrowIfNullOrWhiteSpace(name);
		Name = name;
	}
}
```

Как выбирать:

| Использовать | Когда |
|---|---|
| Конструктор | у типа есть инварианты, которые нужно проверять (валидация, вычисляемые значения) |
| `required` + `init` | для контейнеров данных (модели Mongo, конфиги, события) с кучей полей и без логики |
| Методы с `private set` | объект меняется со временем; у каждого изменения есть имя и проверка |

**Почему у доменных объектов нет публичных сеттеров?** У сеттера нет имени для бизнес-действия. Конструкция `Name = x` не говорит «переименовать»; она не может проверить правила; её можно вызвать откуда угодно. Метод `Rename(x)` легко найти в поиске, протестировать, и он может защитить инвариант (см. A31 в главе 12).

Пункт для интервью: `required` (C# 11) проверяется во время компиляции для инициализаторов объектов. Это не гарантия в рантайме: десериализаторы на основе рефлексии всё ещё могут его проигнорировать (`System.Text.Json` поддерживает `required` начиная с .NET 7; драйвер Mongo — нет, поэтому тебе также нужен атрибут `[BsonRequired]`).

---

## 8. Nullable ссылочные типы

```csharp
#nullable enable

public sealed class ProfileService
{
	private readonly ILogger<ProfileService> _logger;   // никогда не null
	private readonly IProfileCache? _cache;              // опциональная зависимость

	public ProfileService(ILogger<ProfileService> logger, IProfileCache? cache = null)
	{
		_logger = logger;
		_cache = cache;
	}

	public string Normalize(string input) => input.Trim();   // не null на входе и на выходе

	public Profile? TryFind(Guid id) => _cache?.Get(id);    // null означает "не найдено"
}
```

В Smartcat:

- **Монолит**: nullable **не** включён глобально (это большая старая кодовая база). Добавляй `#nullable enable` в самое начало каждого **нового** файла. Когда правишь старый файл, не включай эту фичу на весь файл в том же MR; это превратит изменение из 5 строк в 200 варнингов. Если она нужна тебе для конкретного блока, используй `#nullable enable` ... `#nullable restore` вокруг своего кода.
- **PTS, smartcat-ai-agents**: `Nullable=enable` и `TreatWarningsAsErrors=true` прописаны в `Directory.Build.props`. Если код с nullable компилируется, значит аннотации согласованы.

**Почему это важно:** `NullReferenceException` всё ещё остаётся самым частым исключением в проде для .NET. Nullable-аннотации переносят этот класс багов из рантайма на этап компиляции. Они также документируют намерения: `Profile?` говорит «не найдено — это нормально», `Profile` говорит «не найдено — это баг».

Частая ошибка: везде лепить `!` (null-forgiving), чтобы заткнуть варнинги. Каждый `!` — это заявление «я знаю лучше, чем компилятор». Используй его только тогда, когда можешь объяснить почему (например, после провалидированного биндинга конфига), а не для того, чтобы быстрее закончить.

---
## 9. Общий стиль .NET, который проверяют на ревью

### 9.1 Инструментарий

```xml
<!-- Directory.Build.props (PTS, shortened) -->
<PropertyGroup>
	<Nullable>enable</Nullable>
	<TreatWarningsAsErrors>true</TreatWarningsAsErrors>
	<LangVersion>14</LangVersion>
</PropertyGroup>
```

| Tool | What it does | Why it matters |
|---|---|---|
| `.editorconfig` | отступы (табы в Smartcat), правила именования, предпочтения для `var`, длина строки | единый стиль для IDE, CLI и CI |
| Roslyn analyzers | правила качества кода (CAxxxx), правила стиля (IDExxxx) | находят баги, которые упустит человек |
| `TreatWarningsAsErrors` | варнинг роняет билд | варнинги не копятся |
| `dotnet format` | применяет `.editorconfig` | чинит пробелы (whitespace) без аргументов |

**Почему `TreatWarningsAsErrors`?** В кодовой базе, где разрешены варнинги, их скоро становится 3000, и никто их не читает. Тот самый "possible null dereference" в твоём новом коде просто потеряется. Когда варнинги считаются ошибками (errors), их количество держится на нуле, поэтому каждый новый варнинг сразу бросается в глаза.

D12 (NIT): новые файлы `*.cs` с отступами пробелами. C# в Smartcat использует табы согласно `.editorconfig`. Починить это можно командой `dotnet format whitespace --include <file>`. Максимальная ширина строки в монолите — 120 (`resharper_csharp_max_line_length = 120`).

### 9.2 `IOptions<T>` вместо сырого `IConfiguration` (D5)

```csharp
// BAD (D5): business class reads raw configuration
public sealed class ExportService(IConfiguration configuration)
{
	public int BatchSize => configuration.GetSection("Export").Get<ExportOptions>()!.BatchSize;
}

// GOOD: typed options bound once in the module
public sealed class ExportOptions
{
	public required int BatchSize { get; init; }
}

// Module.cs
services.AddOptions<ExportOptions>()
	.BindConfiguration("Export")
	.ValidateDataAnnotations()
	.ValidateOnStart();

public sealed class ExportService(IOptions<ExportOptions> options)
{
	private readonly int _batchSize = options.Value.BatchSize;
}
```

Почему:

- **Testability.** В тесте можно написать `Options.Create(new ExportOptions { BatchSize = 10 })` вместо того, чтобы собирать фейковое дерево конфигурации.
- **Единое место для ключей.** Имя секции живёт в модуле, а не размазано по десяти классам.
- **Валидация при старте**, а не при первом использовании.
- **Явная зависимость.** Конструктор говорит: «Мне нужны настройки экспорта», а не «Я могу прочитать что угодно».

`IOptions<T>` (singleton, читается один раз), `IOptionsSnapshot<T>` (scoped, перечитывается на каждый запрос), `IOptionsMonitor<T>` (singleton с уведомлением об изменениях). Интервьюеры обожают этот вопрос; смотри главу 05.

В Smartcat: PTS регистрирует настройки через `services.AddConfigOptions<T>()` (хелпер из Smartcat AppPlatform, `project-tasks-service/src/Common/SettingsModule.cs`), а обработчики тасок принимают `IOptions<DeadlineNotificationProcessorConfig>`. Сам по себе `IConfiguration` появляется только в `Module.Load(IServiceCollection, IConfiguration)` — именно там, где правило D5 это разрешает. Для секретов и криптографических конфигов та же проблема классифицируется как уязвимость безопасности (S17, глава 13).

### 9.3 Суффикс `Async` (D15)

```csharp
public Task<Agent?> FindAgentAsync(Guid id, CancellationToken ct);  // smartcat-ai-agents style
public Task<Scope> Get(Guid id, CancellationToken ct = default);    // PTS / monolith style
```

Гайдлайны .NET гласят: «методы, возвращающие awaitable-типы, должны оканчиваться на `Async`». Правило D15 проверяет это в smartcat-ai-agents, а также ругается на обратное: суффикс `Async` у метода, который не возвращает таску. В монолите и PTS этот суффикс в основном не используется (в модуле PTS нет ни одного публичного метода `Task` с таким суффиксом). Следуй правилам репозитория. На интервью упомяни гайдлайн и добавь: «Я следую стилю кодовой базы».

Почему существует этот гайдлайн: он предупреждает вызывающий код о необходимости `await`. Без суффикса вызов `repo.Delete(id);` без `await` выглядит нормально на ревью, но превращается в fire-and-forget. При включённом nullable и `TreatWarningsAsErrors` ошибка CS4014 поймает очевидный случай внутри async-методов; но она не отловит `_ = repo.Delete(id)` или вызов из неасинхронного метода.

### 9.4 Исключения — это не индикатор успеха (D8, MAJOR)

```csharp
// BAD: exception as control flow
public bool IsValidLanguage(string code)
{
	try
	{
		_languageService.Check(code);
		return true;
	}
	catch
	{
		return false;
	}
}

// GOOD: a Try pattern
public bool TryGetLanguage(string code, [NotNullWhen(true)] out Language? language)
{
	language = _languages.GetValueOrDefault(code);
	return language is not null;
}
```

Почему MAJOR, а не MINOR:

- **Стоимость.** Выбрасывание исключения захватывает stack trace. В цикле на 50 000 сегментов это будет видно в профилировщиках CPU.
- **Голый `catch` скрывает реальные падения.** `OutOfMemoryException`, timeout, баг в `Check` — всё это превратится в "invalid language".
- **Шум в мониторинге.** Sentry и логи забиваются ожидаемыми исключениями, поэтому реальные ошибки теряются.

Используй исключения для исключительных ситуаций (нарушенный инвариант, инфраструктурный сбой). Используй `bool TryX(out T)`, `T?` или тип `Result<T>` для ожидаемых исходов, таких как «не найдено» или «невалидный ввод».

### 9.5 Изменяемые объекты через `await` (D6, MAJOR)

```csharp
// BAD: shared mutable list changed across awaits
private readonly List<string> _errors = new();

public async Task Validate(IEnumerable<Item> items)
{
	foreach (var item in items)
	{
		if (!await _checker.IsValid(item))
			_errors.Add(item.Id);   // two concurrent calls corrupt the list
	}
}

// GOOD: local state, immutable result
public async Task<IReadOnlyList<string>> Validate(IEnumerable<Item> items)
{
	var errors = new List<string>();
	foreach (var item in items)
	{
		if (!await _checker.IsValid(item))
			errors.Add(item.Id);
	}
	return errors;
}
```

Почему: после `await` код может продолжить выполнение в другом thread, а между этим могут выполниться другие запросы. Изменяемый объект, который шарится между ними (поле в синглтоне, объект, переданный в две таски), порождает race. Отдавай предпочтение `sealed record` с выражениями `with` или локальному состоянию. Смотри главу 03 (Async и await) и главу 04 (Multithreading).

### 9.6 Мелкие правила читаемости

**Никаких магических чисел (D1, MINOR).**

```csharp
// BAD
if (items.Count > 3) { /* ... */ }
await Task.Delay(5000);

// GOOD
private const int _maxDescriptionItems = 3;
private static readonly TimeSpan _retryDelay = TimeSpan.FromSeconds(5);
```

Почему: имя объясняет суть; константа даёт единое место для изменений. Исключения: `0`, `1`, `-1`, подсказки размера (size hints), тестовые данные. A38 — это то же самое правило для длительностей жизненного цикла (lock TTL, cache TTL, lease): используй именованную константу или класс настроек с коротким doc-комментарием, объясняющим, почему выбрано именно это значение.

Совет: константы `TimeSpan` лучше, чем миллисекунды в `int`. `_retryDelayMs = 5000` всё ещё заставляет читателя заниматься арифметикой; `TimeSpan.FromSeconds(5)` — нет.

**Вложенность глубже двух уровней (D7, MINOR).** Используй guard clauses (ранние выходы):

```csharp
// GOOD
public void Publish(Document? document)
{
	if (document is null)
		return;
	if (!document.IsReady)
		return;

	_publisher.Publish(document);
}
```

**LINQ (D9, NIT).** `Where(p).Any()` -> `Any(p)`; `Where(p).Count() > 0` -> `Any(p)`; один и тот же предикат из нескольких условий в двух местах -> extension-метод в папке с общими утилитами.

**Mongo filter builders (второе правило D23, NIT).** `Builders<T>.Filter.And(a, b)` -> `a & b`. Короче, а результат тот же.
## 10. Политика комментариев: код описывает сам себя

Позиция Smartcat проста: **в продакшен-логике нет инлайн-комментариев, если только они не абсолютно необходимы**. Выражай намерения через имена, небольшие методы и типы.

```csharp
// BAD: комментарий дублирует код
// проверяем, завершён ли scope
if (scope.Status == ScopeStatus.Completed) { /* ... */ }

// GOOD: имя передаёт смысл
if (scope.IsCompleted) { /* ... */ }
```

Когда комментарий допустим:

- **Неочевидный инвариант или воркэраунд** для внешнего бага: пиши *почему*, а не *что*.
- **Док-комментарии на уровне членов (`///`)** для публичных или неочевидных членов, **1–2 строки**.
- **Поля TTL и lease** (A39): короткий блок о том, кто их пишет, кто очищает, максимальное окно устаревания и что происходит при падении. Это единственное место, где ожидается длинный комментарий, потому что контракт невидим в коде.

Правила форматирования:

- **Никакой точки в конце однострочного комментария.** `// Сохраняет старое имя для совместимости`
- **Только английский** в коде, комментариях, именах файлов конфигурации и ключах конфигов (D10). Значения могут быть на любом языке.
- **Максимальная ширина строки** в репозитории (120 в монолите).

Правила ревью для комментариев:

| Rule | Pattern | Severity |
|---|---|---|
| D3 | `TODO`/`FIXME`/`HACK` для фичи, которая уже зарелижена; блочные комментарии вокруг удалённого кода | NIT |
| D26 | "will be improved later", "placeholder for" без тикета | NIT |
| D18 | `TODO` или `placeholder` внутри `Directory.Packages.props` / `*.csproj` | NIT |
| backend checklist | TODO, оставленный в диффе | warning |

Как пофиксить D26: прилинкуй тикет (`// TODO(DEV-12345): удалить после раскатки v2`) или удали его. Обещание без тикета никогда не выполняется.

Почему так строго? Комментарии устаревают. Компилятор проверяет код; никто не проверяет комментарии. Неправильный комментарий хуже, чем его отсутствие, потому что читатель ему доверяет. Длинным рассуждениям место в описании merge request, где они привязаны к изменению и его дате.

---

## 11. Локальные функции

Используй их с осторожностью: только когда они **значительно** упрощают код по сравнению с приватным методом. «Метод используется только здесь» — недостаточная причина.

```csharp
// Нормально: итератор с ранней валидацией аргументов
public static IEnumerable<T> Batch<T>(IEnumerable<T> source, int size)
{
	ArgumentNullException.ThrowIfNull(source);
	ArgumentOutOfRangeException.ThrowIfLessThan(size, 1);
	return iterate();

	IEnumerable<T> iterate()
	{
		// ... yield return batches
		yield break;
	}
}
```

Почему нужна осторожность: локальная функция прячется внутри длинного метода, неявно захватывает переменные (что может аллоцировать замыкание) и не может быть протестирована отдельно. У приватного метода есть видимая сигнатура и своё место в порядке членов класса. Хорошие случаи: итераторы или async-методы, которые должны выполнить раннюю валидацию аргументов, и небольшие рекурсивные хелперы. Помечай их как `static`, когда им не нужны захваты.

---

## 12. Правила гигиены MR в серии D

Некоторые D-правила касаются не строк кода. Они касаются изменения в целом.

| Rule | Pattern | Severity | Why |
|---|---|---|---|
| D2 | мёртвый код после merge: новые методы без ссылок на них, `*Old.cs`, `*V2.cs`, «наследие из ветки» | MAJOR | мёртвый код выглядит как живой; следующему разработчику придётся его поддерживать |
| D11 | пререлизный NuGet (`-alpha`, `-beta`, `-rc`, `-preview`) запинен для продакшена | BLOCKER | нестабильный API и никаких гарантий поддержки. Исключение: `Microsoft.Agents.AI`, версия до 1.0 by design (MINOR) |
| D25 | один MR смешивает несколько ID задач и доменов модулей | MINOR | невозможно отревьюить, откатить или зарелизить одну часть |
| D27 | в заголовке написано «bump X to Y», но в диффе этого нет | BLOCKER | описание MR — это заявление; мы шипим реальность, а не намерения |
| D28 | ветка сильно отстаёт от таргета; дифф показывает фейковые «удаления» | MAJOR | ревьюеры тратят время впустую; делай rebase перед ревью |

Проверка D28: `git rev-list --count <branch>..<target>` (commit-ы в таргете, которых нет в ветке). Если их больше 10 -> сначала сделай rebase.

Это напрямую связано с главой 12 (Code review): хороший MR — маленький, честный и актуальный.

---

## В Smartcat (сводка внутренних конвенций)

- `.editorconfig` в каждом репозитории — это источник истины; табы; 120 колонок в монолите.
- Монолит и PTS: приватные методы в `camelCase`; smartcat-ai-agents: везде PascalCase.
- Приватные поля, приватные константы и приватные static readonly: `_camelCase`.
- Модели Mongo: `sealed`, `required` + `init`, `[BsonElement("camelCase")]`, `[BsonRequired]`, enum-ы как строки. Более старый код использует конструктор + `private set`; и то, и другое нормально оставлять.
- Разделяй типы для сущностей БД, API-запросов и API-ответов.
- Новые индексы: `IDX_` / `UDX_` с полями в имени. Никогда не переименовывай существующий индекс `IX_`.
- Члены класса: public, internal, protected, private методы/свойства, затем приватные const и поля.
- Монолит: `#nullable enable` в каждом новом файле. Сервисы: глобальный nullable + warnings as errors.
- Тесты: `Should_x_when_y`, AAA с пустыми строками (глава 10 (Unit and integration testing)).
- Никаких инлайн-комментариев в продакшен-логике, если только они не абсолютно нужны; `///` 1–2 строки; никаких точек в конце.

---
## Уголок интервью

### Ты на месте кандидата

**1. Зачем команде использовать camelCase для приватных методов, если гайдлайны .NET говорят писать в PascalCase?**
Хороший ответ включает:
- Область видимости понятна прямо в месте вызова; ты сразу знаешь, что изменение локальное.
- Это зашито в .editorconfig репозитория, поэтому за правилом следит тулинг, а не твоя память.
- Единообразие внутри кодовой базы важнее общих гайдлайнов. Ты следуешь ему, а изменения обсуждаешь один раз.

**2. Зачем вешать `[BsonElement("name")]` на каждое поле, если драйвер умеет мапить по конвенции?**
- Это отвязывает имя в C# от имени сохраненного поля; переименования становятся безопасными.
- Предотвращает нестыковки PascalCase/camelCase между моделью, миграцией и индексом.
- Делает схему хранения явной на код-ревью.

**3. Зачем хранить enum как строку в MongoDB?**
- Хранение в виде int молча ломается, когда кто-то меняет порядок или вставляет новое значение.
- Сырые документы легко читать во время инцидентов.
- Внешние тулы могут делать запросы без знания самого enum.
- Стоит пару лишних байт; оно того стоит.

**4. Почему бы не использовать один класс для сущности в БД и ответа API?**
- Риск mass-assignment на входе.
- Внутренние изменения утекают в публичный контракт и наоборот.
- Разные технические требования (BSON-атрибуты против DTO, удобного для сериализатора).

**5. `required` + `init` против конструктора: когда что использовать?**
- Конструктор: инварианты, валидация, вычисляемые значения.
- `required` + `init`: контейнеры данных с кучей полей; проверка полноты на этапе компиляции.
- Упомяни, что `required` форсится не каждым сериализатором; добавляй `[BsonRequired]` или валидацию на старте.

**6. Что дает `TreatWarningsAsErrors` и чего это стоит?**
- Количество ворнингов остается нулевым, поэтому новые ворнинги сразу видно.
- Цена: обновления (новые анализаторы, новый SDK) могут сломать билд; тебе нужна политика для suppressions (через `#pragma` с причиной или настройка severity в .editorconfig).

**7. `IOptions<T>` против `IOptionsSnapshot<T>` против `IOptionsMonitor<T>`?**
- Синглтон читается один раз / scoped на каждый запрос / синглтон с коллбеками на изменения.
- Snapshot нельзя заинжектить в синглтон.
- Зачем вообще нужны типизированные опции: тестируемость, валидация, единое место для ключей.

**8. Когда нормально поймать исключение и вернуть false?**
- На границе с third-party API, которое сигнализирует об ошибках только исключениями, при этом ловя **конкретный** тип исключения и с логированием.
- Никогда не делай голый `catch`; никогда не делай этого внутри своего домена, где можно написать метод Try.

**9. Почему магические числа — это проблема, если код работает?**
- Смысл теряется; для изменения нужно искать и угадывать; одно и то же значение может разъехаться в двух разных местах.
- Временные интервалы (durations): предпочитай константы `TimeSpan` или опции с причиной в doc-комментарии.

**10. Как ты относишься к комментариям?**
- Код говорит «что»; имена говорят «почему» на микроуровне; комментарии нужны только для неочевидных «почему».
- Комментарии протухают и не компилируются.
- `///` на публичном API, коротко. Длинные рассуждения — в описании MR.

**11. Почему нельзя переименовывать существующий индекс?**
- Идентичность индекса — это его имя; переименование = drop + create.
- Долгий билд на больших коллекциях, нагрузка на primary, окно, когда индекса вообще нет.

**12. Как включить nullable в большой легаси-кодовой базе?**
- Пофайлово для нового кода (`#nullable enable`); никогда не включай его на весь старый файл в рамках фичевого MR.
- Затем модуль за модулем, отдельными MR, включая warnings as errors, как только модуль очищен.

**13. Что не так со спорами про суффикс `Async` на ревью?**
- Это вопрос конвенции репозитория; ответ лежит в кодовой базе. Ссылайся на правило, а не на вкусовщину.

### Ты на месте интервьюера

**О чем спрашивать.** Дай класс на 30–40 строк, в котором намешано: Mongo-модель с `{ get; set; }`, используемая как ответ API, enum, сохраненный как int, `try/catch return false`, магическое `5000`, сырой `IConfiguration`, лямбда `_`, используемая как значение, и комментарий, который просто повторяет код. Попроси: «Проведи ревью, как если бы это был MR. Отсортируй находки по важности».

**Вопросы на глубину.**
- «За какие из этих вещей ты бы заблокировал MR, а какие просто бы упомянул?» (калибровка)
- «Команда настаивает на int enum ради экономии места. Переубеди их или прими это, но с какой страховкой?»
- «Сейчас API и БД шарят одну модель. Как распилить ее без даунтайма?»
- «Твой .editorconfig говорит использовать camelCase для приватных методов, но анализаторы стоят только на suggestion. Ты бы повысил severity? Что будет с 4000 старых нарушений?»

**Зеленые флаги.**
- Сортирует находки по риску: exception-as-success и общая модель — в начале, нейминг — в конце.
- Объясняет каждое правило через сценарий поломки, а не «потому что так написано в гайде».
- Знает, что конвенции зависят от репозитория, и смотрит в репо, прежде чем спорить.
- Предлагает конкретный фикс для каждой находки, включая план миграции для уже сохраненных данных.

**Красные флаги.**
- Тратит пять минут на пробелы и отступы, но упускает общую модель для БД и API.
- «Я бы переименовал индекс, чтобы он следовал новой конвенции» (непонимание цены таких действий).
- Называет стиль «субъективным» и отказывается следовать правилам команды, или наоборот: не может объяснить ни одного правила дальше чем «это стандарт».

**Матрица оценки.**

| Уровень | Сигналы |
|---|---|
| Junior | находит проблемы с неймингом и магическими числами; не может объяснить почему; не ранжирует по severity |
| Senior | находит все проблемы; объясняет сценарии поломок; сортирует по severity; предлагает фиксы |
| Staff | продумывает процесс раскатки (enum как строка на существующих данных, распил модели без даунтайма, раскатка severity для анализатора); отделяет конвенцию репозитория от общих истин; знает, когда *не* нужно менять старый код |
## Упражнения

1. **Исправь модель.** Перепиши этот класс по паттерну Smartcat и перечисли каждое изменение с указанием причины.

   ```csharp
   public class Invoice
   {
   	public ObjectId Id { get; set; }
   	public Guid AccountId { get; set; }
   	public InvoiceState State { get; set; }   // сегодня сохраняется как int
   	public string Number { get; set; }
   	public DateTime? PaidAt { get; set; }
   }
   ```

2. **Найди замечания для review.** Перечисли найденные проблемы с их severity (BLOCKER/MAJOR/MINOR/NIT):

   ```csharp
   public class LimitChecker
   {
   	private readonly IConfiguration _cfg;
   	private const int MaxItems = 50;

   	public LimitChecker(IConfiguration cfg) { _cfg = cfg; }

   	public bool CanAdd(Workspace ws, int accountItems)
   	{
   		try
   		{
   			Check(ws, accountItems);
   			return true;
   		}
   		catch { return false; }
   	}

   	// проверяет лимит.
   	private void Check(Workspace ws, int items)
   	{
   		if (items > int.Parse(_cfg["Limits:Max"]!) || items > MaxItems) throw new LimitException();
   	}
   }
   ```

3. **Именование индексов.** Ты добавляешь уникальный индекс для `(accountId, slug)` и неуникальный индекс для `(state, upTime)` в существующую коллекцию, в которой уже есть `IX_State`. Назови новые индексы и скажи, что ты сделаешь с `IX_State`.

4. **Чистка комментариев.** Перепиши эти комментарии или удали их:
   - `// увеличиваем счетчик.`
   - `// позже будет улучшено`
   - `// мы пропускаем заархивированные scope'ы, так как progress service их игнорирует и ушел бы в бесконечный цикл`

5. **Repo-детектив.** Открой `.editorconfig` и `Directory.Build.props` в двух repo, с которыми ты работаешь. Выпиши пять отличий и правило, которому ты будешь следовать в каждом repo.

<details>
<summary>Заметки к ответам</summary>

**1.** `sealed`; `[BsonId, BsonRequired] public required ObjectId Id { get; init; }`;
`[BsonElement("accountId"), BsonRequired] required Guid AccountId`;
`[BsonElement("state"), BsonRequired, BsonRepresentation(BsonType.String)] required InvoiceState State`;
`[BsonElement("number"), BsonRequired] required string Number`;
`[BsonElement("paidAt"), BsonIgnoreIfNull] DateTime? PaidAt { get; init; }`. Изменение enum — это **миграция данных**, а не просто изменение кода: сохраненные значения являются `int`'ами. План: поддержать чтение обеих форм (кастомный сериализатор или миграция, которая перезаписывает поле), смигрировать, затем переключиться. Проверь текущие сохраненные имена элементов перед добавлением `[BsonElement]`: если в данных лежит `"AccountId"`, сохрани это имя или напиши миграцию. Кроме того: изменения `PaidAt` должны происходить в именованном методе, а не в setter'е. Пометь файл `#nullable enable` в монолите.

**2.** MAJOR D8: exception в качестве успешного результата с пустым `catch`. MINOR D5: сырой `IConfiguration` в бизнес-классе, парсится при каждом вызове (также есть риск `FormatException` в runtime). MINOR D17/D19: `ws` — это `Workspace`, но параметр называется `accountItems`. NIT D13: `MaxItems` должно быть `_maxItems`. NIT: приватный метод `Check` должен называться `check` в монолите/PTS (PascalCase в `smartcat-ai-agents`). NIT: комментарий дублирует название и заканчивается точкой; удали его.
Исправление: `LimitOptions` через `IOptions<LimitOptions>`, `bool CanAdd(...) => items <= _maxItems`.
Также задайся вопросом: почему тут два лимита (в config и константа)? Это вопрос дизайна, скорее всего баг.

**3.** `UDX_AccountId_Slug` (уникальный, в рамках тенанта — см. A27 в главе 12) и
`IDX_State_UpTime`. Оставь `IX_State` как есть. Если новый составной индекс делает его избыточным (тот же префикс `state`), удали его в **отдельной AfterRelease-миграции** после проверки query plans.

**4.** Удали первый (он повторяет код; лучше дай переменной нормальное имя). Второй: добавь ticket `// TODO(DEV-NNNNN): ...` или удали. Третий — это валидный комментарий «почему»; сократи: `// Progress service игнорирует заархивированные scope'ы, поэтому их включение приводит к бесконечному циклу.`

**5.** Ожидаемые находки для монолита в сравнении с `smartcat-ai-agents`: casing приватных методов, суффикс `Async`, глобальный `nullable` против per-file, именование тестов, severity анализаторов.

</details>

---

## Итоги

- `.editorconfig` в repo и файл, который ты редактируешь, важнее общих гайдов и личных предпочтений.
- Монолит/PTS: приватные методы — `camelCase`; приватные поля и константы — `_camelCase`.
- Mongo-модели: `sealed`, `required` + `init`, явный `camelCase` в `[BsonElement]`, `[BsonRequired]`, enum'ы как строки.
- Держи сущность БД, API-запрос и API-ответ отдельными типами.
- Новые индексы: `IDX_` / `UDX_` с именами полей; никогда не переименовывай существующие `IX_`-индексы.
- `IOptions<T>` вместо `IConfiguration` в бизнес-классах; валидируй при старте.
- Исключения нужны для сбоев, а не для возврата «false». Используй `Try`-методы или объекты результатов (D8 — это MAJOR).
- Никаких магических чисел; используй константы `TimeSpan` или опции конфигурации для длительностей.
- Код должен говорить сам за себя: inline-комментарии только для неочевидного «почему»; `///` на 1–2 строки.
- `TreatWarningsAsErrors` + `nullable` превращают целые классы багов в ошибки компиляции.

Колода Anki: anki/02-code-style.txt
