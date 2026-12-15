<!-- src-sha256: 0660ba2b3750 -->
# 06. Архитектурные паттерны в Smartcat: модульный монолит, bounded contexts, сервисы

## Почему эта глава важна

Интервью на senior и staff почти всегда включают этап design. Интервьюер не хочет видеть диаграмму с двадцатью квадратиками. Он хочет увидеть, что ты умеешь проводить границы, защищать их и понимать их цену. Smartcat — отличный учебный пример, потому что в нем сочетаются оба стиля: большой модульный монолит и растущий набор сервисов, которые из него выделили. Если ты понимаешь, почему существует каждая граница, ты сможешь ответить на вопрос «монолит или микросервисы?» реальными компромиссами, а не лозунгами. В повседневной работе те же правила решают, будет ли твой merge request (MR) небольшим и безопасным изменением или изменением, которое все сломает другой команде.

## Что ты сможешь делать

- Объяснять разницу между модульным монолитом и микросервисами, и почему в Smartcat работают оба.
- Описывать структуру модулей (`Contract` / `Module` / `WebModule` / `TaskModule` / `ConsumerModule` / `Tests`) и то, как загрузка по ролям в `Modules.cs` решает, что запускать в каждом pod.
- Называть семь правил границ и замечать их нарушения на code review.
- Проектировать read model на основе событий для downstream-сервиса и объяснять, почему это лучше синхронного вызова.
- Настраивать вызов от сервиса к сервису через опубликованный `ApiClient`, со слоями конфигов и аутентификацией.
- Говорить о consistency, latency, автономии команд и стоимости поддержки на system-design интервью.

---

## 1. Общая картина: один монолит и много сервисов

**Концепция.** Smartcat — это платформа для перевода и локализации. Жизненный цикл проекта выглядит так: загрузка файлов, перевод в CAT редакторе (CAT = computer-assisted translation), прохождение workflow stages и назначение assignment, затем биллинг и маркетплейс. Ядро этого процесса живет в одном большом приложении на .NET 10 — **монолите** (`smartcat/`). Вокруг него есть сервисы, каждый из которых отвечает за одну бизнес-область.

В Smartcat (из документации по workspace и репозиториям):

| Deployable | Repo | Чем владеет |
|---|---|---|
| Smartcat монолит | `smartcat/` | Проекты, CAT, редактор, биллинг, маркетплейс, около 40 контекстов `Features/*` |
| Project Tasks Service (PTS) | `project-tasks-service/` | Project tasks, assignment, приглашения, шаблоны assignment |
| Work Orders Service (WOS) | `work-orders-service/` | Work orders (заказы для vendor) |
| Scol | `Scol/` | Пользователи, supplier, данные для аутентификации |
| File Disassembling (FDA) | `filedisassembling/` | Парсинг исходных файлов в сегменты и обратно |
| Feature Flags Service | `feature-flags-service/` | Хранение значений фичей |
| File Management (Drive) | `file-management-service/` | Файлы |
| AI-сервисы | `smartcat-ai-agents/`, `skill-hub/`, ... | AI Agents и скиллы |

Над одним только монолитом работают около 11 команд. В нем вручную регистрируется около 190 Module.

```mermaid
flowchart LR
    subgraph Monolith["Smartcat monolith (.NET 10)"]
        CAT[Cat / Projects]
        BIL[Billing]
        MKT[Marketplace]
        PTF[Features/ProjectTasks<br/>adapter to PTS]
        WOF[Features/WorkOrders<br/>adapter to WOS]
    end
    PTS[(Project Tasks Service)]
    WOS[(Work Orders Service)]
    SCOL[(Scol)]
    FDA[(FDA)]
    K{{Kafka}}

    CAT -- domain events --> K
    K -- Project*/Document*/Segment* events --> PTS
    SCOL -- user events --> K
    WOS -- work order events --> K
    K --> BIL
    PTF -- ApiClient HTTP --> PTS
    WOF -- ApiClient HTTP --> WOS
    CAT -- ApiClient HTTP --> FDA
    CAT -- ApiClient HTTP --> SCOL
```

**Почему это выглядит так.** Сначала появился монолит. По мере роста команд и нагрузки некоторые контексты были вынесены в собственные сервисы. Теперь монолит общается с ними двумя способами: он **вызывает** их через типизированные HTTP-клиенты, и он **реагирует** на их события в Kafka. Они также реагируют на его события. Обрати внимание на направление стрелок: PTS получает данные монолита через события, а не обратным вызовом. Это направление — правило, а не случайность (раздел 9, правило 4).

**Совет.** Когда ты присоединяешься к команде, первым делом нарисуй эту картинку для своего контекста: кто присылает мне события, кого я вызываю, кто вызывает меня. Это займет десять минут и сэкономит недели.

---

## 2. Модульный монолит против микросервисов

**Концепция.** *Модульный монолит* — это один развертываемый бинарник со строгими внутренними границами. *Микросервисная архитектура* — это множество развертываемых единиц, каждая со своим хранилищем данных, которые общаются по сети. И то, и другое может быть спроектировано хорошо или плохо. Монолит без границ — это «большой комок грязи» (big ball of mud). Микросервисы без границ — это «распределенный монолит»: вся боль сети, никакой независимости.

| Аспект | Модульный монолит | Микросервисы |
|---|---|---|
| Deployment | Один бинарник, один pipeline | Множество pipeline, независимые релизы |
| Consistency | Одна база данных, транзакции между модулями возможны (но не рекомендуются) | Eventual consistency между сервисами; outbox и события |
| Latency | Внутрипроцессные вызовы (наносекунды) | Сетевые вызовы (миллисекунды), retry, timeout |
| Автономия команд | Общий релизный цикл, общая сборка, общий `Directory.Packages.props` | Команда владеет своим репозиторием, релизом и дежурствами |
| Рефакторинг через границы | Дешево: одна IDE, одна компиляция | Дорого: версионированные контракты, синхронные merge request |
| Стоимость поддержки | Нужно мониторить одну вещь | N сервисов, N дашбордов, N конфигов, распределенная трассировка |
| Масштабирование | Масштабируется весь бинарник (Smartcat масштабируется по ролям, см. раздел 6) | Каждый сервис масштабируется под свою нагрузку |
| Изоляция сбоев | Утечка памяти в одном модуле может убить pod | Падающий сервис ухудшает работу одной фичи |

**Почему в Smartcat есть и то, и другое.** Модульный монолит — это правильное начало: ты можешь двигаться быстро и дешево менять решения о границах. Ты выделяешь сервис, когда у одного контекста есть четкая причина уйти:

- другой профиль масштабирования (PTS — самый нагруженный концентратор событий Kafka на платформе);
- команде нужен свой ритм релизов;
- другие технологические требования или требования к рантайму (FDA парсит файлы тяжелыми библиотеками);
- четкая, стабильная граница, которая уже существует внутри монолита.

Последний пункт — ключевой. Ты не сможешь дешево выделить контекст, если он запутан с остальными. Правила границ монолита существуют отчасти для того, чтобы каждый контекст был *готов к выделению*, даже если он никогда не уедет.

**Частая ошибка.** Говорить, что «микросервисы лучше масштабируются» как общую истину. Монолит, разделенный по ролям (Web pod, Processing pod), тоже масштабируется горизонтально. То, что микросервисы дают на самом деле — это *независимые изменения и владение*, и ты платишь за это consistency и стоимостью поддержки.

**Совет.** На интервью начинай с того, что «это зависит от структуры команды и стоимости координации», а затем приведи одну конкретную причину для выделения и одну конкретную причину, чтобы остаться. Закон Конвея (структура системы копирует структуру коммуникаций организации, которая ее создает) — отличное, нейтральное название, о котором стоит упомянуть здесь.

---
## 3. Путь strangler: как контексты покидают монолит

**Концепция.** *Паттерн strangler fig* заменяет часть легаси-системы шаг за шагом. Новый код растет рядом со старым, трафик переводится небольшими порциями, и старая часть удаляется, когда ее больше ничего не использует. Smartcat следует по этому пути. Правила самого монолита говорят об этом прямо: несколько контекстов «уже вынесены в собственные сервисы (`project-tasks-service`, `scol`, `organization`, `work-orders`, ...)».

```mermaid
flowchart TB
    subgraph S1["Step 1: context inside the monolith"]
        A1[Features/ProjectTasks.Module<br/>owns model + Mongo collections]
    end
    subgraph S2["Step 2: service exists, monolith keeps an adapter"]
        A2[Features/ProjectTasks.Module<br/>binds PTS ApiClient] -->|HTTP| P2[(PTS)]
        M2[Monolith contexts] -->|events| K2{{Kafka}} --> P2
    end
    subgraph S3["Step 3: service owns its read path"]
        P3[(PTS read model<br/>fed only by events)]
        F3[Frontend / BFF composes<br/>foreign display fields]
        F3 --> P3
    end
    S1 --> S2 --> S3
```

**В Smartcat: как шаг 2 выглядит в коде.** В монолите всё ещё есть `Features/ProjectTasks/ProjectTasks.Module`, но теперь этот модуль биндит клиент PTS, а не владеет данными:

```csharp
// smartcat/Features/ProjectTasks/ProjectTasks.Module/Module.cs (abbreviated)
public sealed class Module : ServiceProviderModule
{
    public override void Load(IServiceCollection serviceCollection, IConfiguration configuration)
    {
        bindPtsApi(serviceCollection);

        serviceCollection.AddSingleton<IProjectTaskService, ProjectTaskService>();
        serviceCollection.AddSingleton<IMyTasksService, MyTasksService>();
        // ... about 40 more registrations
    }

    private void bindPtsApi(IServiceCollection serviceCollection)
    {
        serviceCollection.AddSingleton(sp => sp.GetRequiredService<IProjectTaskServiceConnection>().ProjectTasksApi);
        serviceCollection.AddSingleton(sp => sp.GetRequiredService<IProjectTaskServiceConnection>().AssignmentTemplatesApi);
    }
}
```

То же самое касается и `Features/WorkOrders`: его сервисы и тесты ссылаются на `Smartcat.WorkOrdersService.ApiClient`. Папка фичи остается в качестве *anti-corruption layer* (тонкого слоя трансляции, который не пускает чужую модель в твою) между вызывающим кодом в монолите и сервисом.

**Почему маленькими шагами.** В документации PTS описан такой порядок: «забрать запрос, затем отделить внешние колонки, затем убрать монолит из пути чтения» (own the query, then split foreign columns, then drop the monolith from the read path), каждый шаг закрепляется с помощью *characterization test* (теста, который фиксирует текущее поведение кода, чтобы ты сразу заметил его изменения). Масштабное переписывание (big-bang rewrite) переносит все риски на один релиз. Маленькие шаги позволяют сделать каждый релиз обратимым.

**Частая ошибка.** Вынести сервис, но оставить синхронный вызов обратно в монолит «на время». Это создает цикл (`monolith -> PTS -> monolith`). Теперь ни одна из сторон не может независимо делать deploy или падать. PTS запрещает это категорически.

**Совет.** Если на собеседовании спросят: «как бы ты распилил этот монолит?», опиши путь strangler, а не целевую картинку. Именно в этом пути кроется настоящая инженерия.

---

## 4. Bounded contexts и командное владение

**Концепция.** *Bounded context* (из Domain-Driven Design, DDD) — это область, внутри которой одна модель и один словарь остаются согласованными. «Task» в PTS означает единицу работы по переводу с дедлайном. «Task» в `Smartcat.TaskProcessing` означает фоновую джобу. Одно слово, две модели, два контекста.

В Smartcat каждая папка `Features/*` — это bounded context, которым владеет команда, **примерно 1:1 с `CODEOWNERS`**. Файл `CODEOWNERS` мапит пути на команды:

```text
/Features/Preview                                   @file-format-support-team
/Features/Cat/Core.Cat.Module/Organizations/        @enterprise-readiness-team
/Features/Cat/DocumentProcessing.TaskModule/ImportExport/        @file-format-support-team
/Features/Cat/DocumentProcessing.TaskModule/ImportExport/WebSync/ @team_connectors
```

Обрати внимание на слово «примерно». `Features/Cat` — старая и большая папка, поэтому вложенными в нее папками владеют сразу несколько команд. Это признак слишком большого контекста. В репозитории PTS наблюдается тот же паттерн, но в меньшем масштабе: `@workflow-experience-team` владеет основным `ProjectTasks.Module`, а `@assignments-experience-team` владеет `AssignmentTemplates.Module` и обработчиками для assignment.

**Почему владение важно для архитектуры.** Граница, которой не владеет ни одна команда, разрушается. Когда одна команда владеет одним контекстом, она может свободно менять его внутренности и должна сохранять стабильным только публичный интерфейс. Если MR затрагивает три зоны из `CODEOWNERS`, потребуются ревью от трех команд. Эта цена — полезный сигнал: она говорит тебе, что изменение пересекает границы.

**Совет.** Перед редактированием выполни `git log` и прочитай `CODEOWNERS` для папки. Правило 1 ниже начинается со слов: «знай, в каком контексте ты находишься и кто им владеет».

---
## 5. Структура модулей внутри монолита

**Концепция.** Каждая фича разбита на несколько проектов по *зоне ответственности и роли*:

| Проект | Роль | Загружается в |
|---|---|---|
| `{Feature}.Contract` | Публичный интерфейс: интерфейсы, DTO, контракты обработчиков событий. Другие контексты могут ссылаться **только** на это. | Все роли |
| `{Feature}.Module` | Доменная логика и логика приложения, репозитории, Mongo-модели | Все роли |
| `{Feature}.WebModule` | Контроллеры ASP.NET Core, request-модели, web-мапперы | Web |
| `{Feature}.TaskModule` | Обработчики фоновых задач (`Smartcat.TaskProcessing`) | Processing |
| `{Feature}.ConsumerModule` | Обработчики событий Kafka | Processing |
| `{Feature}.Tests` | Тесты NUnit + FakeItEasy | (тесты) |

В Smartcat реальная фича Billing выглядит так (в сокращении):

```text
smartcat/Features/Billing/
├── Billing.Contract/          # published interfaces + models
│   └── PaidServices/
├── Billing.Module/            # domain logic, repositories
├── Billing.WebModule/
│   ├── Controllers/           # AccrualsController, InvoicesController, ...
│   ├── Models/  Services/  Helpers/
│   └── WebModule.cs           # AddController<T>() list
├── Billing.TaskModule/
│   ├── Invoices/  Payout/  PaymentReminders/  Smartwords/  ...
├── Billing.ConsumerModule/
│   ├── Projects/  WorkOrders/  ProjectTasks/  Invoices/  ...
├── Billing.Tests/
└── Stripe/
```

Взгляни на `Billing.ConsumerModule`: там есть папки с именами `Projects`, `WorkOrders`, `ProjectTasks`. Billing узнаёт о других контекстах, **потребляя их события**, сгруппированные по источнику. Это правило 3 на практике.

```mermaid
flowchart TB
    subgraph Feature["Features/Billing"]
        C[Billing.Contract<br/>публичный интерфейс]
        M[Billing.Module<br/>домен + репозитории]
        W[Billing.WebModule<br/>контроллеры]
        T[Billing.TaskModule<br/>фоновые задачи]
        CM[Billing.ConsumerModule<br/>Kafka-обработчики]
        TS[Billing.Tests]
    end
    W --> M
    T --> M
    CM --> M
    M --> C
    TS -.-> M
    Other[Другая фича] -->|разрешено| C
    Other -.->|запрещено| M
```

Web-модуль регистрирует свои контроллеры явно. Контроллер также содержит `[TSModule]`, который управляет генератором TypeScript-клиента (TSClientGen) для фронтенда:

```csharp
// smartcat/Features/Billing/Billing.WebModule/WebModule.cs (abbreviated)
public class WebModule : ServiceProviderModule
{
    public override void Load(IServiceCollection serviceCollection, IConfiguration configuration)
    {
        AddController<AccrualsController>();
        AddController<InvoicesController>();
        AddController<PaymentConstantsController>();
        // ...
        serviceCollection.AddScoped<JobModelMapper>();
    }
}

// smartcat/Features/Billing/Billing.WebModule/Controllers/PaymentConstantsController.cs
[TSModule("payment-constants")]
[Route("api/payment-constants")]
[ResponsibleTeamsControllerFilter(ResponsibleTeams = ResponsibleTeams.FinanceExperience)]
public class PaymentConstantsController : BaseUIController
{
    [HttpGet("job-cost-limits")]
    public IReadOnlyDictionary<Currency, decimal> GetJobCostLimit()
        => PaymentConstantsCache.JobCostLimitsByCurrency.Value;
}
```

**Зачем делить по ролям.** Web pod-у не нужны consumer-ы Kafka. Processing pod-у не нужны контроллеры. Разделение проектов позволяет хосту загружать только то, что нужно роли, и сохраняет честность зависимостей: `TaskModule` не сможет случайно зависеть от `HttpContext`.

На `ResponsibleTeamsControllerFilter` стоит обратить внимание. Ошибки и метрики с этого контроллера тегируются командой-владельцем. Владение прописано не только в `CODEOWNERS`; оно доходит до production-телеметрии.

**Частая ошибка.** Класть общий хелпер в `Core/` «потому что он нужен двум фичам». `Core/` — это общее ядро: каждое изменение там затрагивает каждую команду. Добавляй туда код только с осторожностью.

---

## 6. Корень композиции: `Modules.cs` и загрузка по ролям

**Концепция.** *Корень композиции (composition root)* — это то самое место, где приложение собирается воедино. В монолите это `WebApplication/WebService/Modules.cs`. Здесь **нет auto-discovery**: каждый модуль — это написанный вручную вызов `.Module<T>()`, сгруппированный по роли.

```csharp
// smartcat/WebApplication/WebService/Modules.cs (abbreviated)
public static IWebApplicationBuilderConfigurator ConfigureModules(
    this IWebApplicationBuilderConfigurator builder,
    IReadOnlyCollection<AppRole> appRoles)
{
    if (appRoles.Count == 0)
        throw new InvalidOperationException("App roles are empty");

    builder = ConfigureCommonModules(builder);

    if (appRoles.Contains(AppRole.Web) || appRoles.Contains(AppRole.SignalR))
        builder = configureCommonWebModules(builder);
    if (appRoles.Contains(AppRole.Processing))
        builder = configureProcessingModules(builder);   // TaskModules + ConsumerModules
    if (appRoles.Contains(AppRole.SignalR))
        builder = configureSignalRModules(builder);
    if (appRoles.Contains(AppRole.Web))
        builder = configureWebModules(builder);          // WebModules
    if (appRoles.Contains(AppRole.Admin))
        builder = configureAdminAppModules(builder);
    if (appRoles.Contains(AppRole.ClientPortal))
        configureClientPortalModules(builder);

    return builder;
}

private static IWebApplicationBuilderConfigurator configureProcessingModules(
    IWebApplicationBuilderConfigurator builder) => builder
        .Module<Smartcat.TaskProcessing.TaskProcessingRunnerModule>()
        .Module<Smartcat.Billing.TaskModule>()
        .Module<Smartcat.Billing.ConsumerModule>()
        .Module<Smartcat.Marketplace.ConsumerModule>()
        .Module<Smartcat.Marketplace.TaskModule>();
        // ...
```

Роли берутся из **RunProfile** (`WebApplication/WebService/Settings/RunProfile.cs`):

| `--profile` | Роли | Типичный набор pod-ов |
|---|---|---|
| `Web` | Web | HTTP API и UI |
| `Processing` | Processing | Обработчики задач, consumer-ы Kafka, ретранслятор outbox |
| `SignalR` | SignalR | Real-time push в UI, питается из топика Kafka |
| `Admin` | Admin | Приложение Admin |
| `ClientPortal` | ClientPortal | Портал ClientPortal |
| `FullWeb` (по умолчанию) | Web + SignalR + Processing | Локальная разработка |

В Kubernetes каждый профиль — это свой набор pod-ов, поэтому один бинарник запускается как шесть наборов ролей. Именно так монолит масштабируется по *типу нагрузки*: ты можешь добавить Processing pod-ы во время тяжелого импорта без добавления Web pod-ов.

**Зачем нужна явная регистрация.** Auto-discovery (сканирование сборок, регистрация всего подряд) — это удобно, но скрывает, что и где запущено. С явным списком ты можешь прочитать в одном файле, какие именно модули загружает Processing pod. Ревьюер видит новый модуль прямо в diff-е.

**Частая ошибка (настоящая ловушка).** Ты добавляешь новый `*.Module.cs` или новый контроллер и забываешь его зарегистрировать. Код компилируется, приложение запускается, а модуль **тихо остается незагруженным**. Никаких ошибок. И еще: поместить consumer или task-модуль не в ту группу ролей. В production Web и Processing — это разные pod-ы, и инфраструктура процессинга (например, `TaskProcessingRunnerModule`) зарегистрирована только в группе Processing. Модуль не в той группе, скорее всего, вообще не запустится, или будет работать в pod-ах, ресурсы которых на это не были рассчитаны. Локально это работает только потому, что `FullWeb` загружает всё.

**Совет.** После добавления модуля тестируй его локально с `--profile Processing` или `--profile Web`, а не только с дефолтным `FullWeb`.

**Взгляд интервьюера.** «Зачем монолиту нужны RunProfile?» Сильный ответ: разные нагрузки имеют разные требования к масштабированию и отказоустойчивости. Медленный Kafka consumer не должен забирать все thread-ы HTTP-запросов; deploy хотфикса в Web не должен перезапускать долгоиграющие задачи.

---
## 7. Структура микросервисов

**Концепция.** Сервисы Smartcat, построенные на платформе, имеют общую структуру. PTS в Smartcat:

```text
project-tasks-service/src/
├── Service/                 # host: Program.cs, Server.cs (role -> profile), config, NLog/Sentry
├── WebModule/               # controllers
├── ProjectTasks.Module/     # core domain: Managers, Services, DAL, Validators, TaskProcessing
├── AssignmentTemplates.Module/   # second domain module, owned by another team
├── ConsumerModule/          # Kafka inbound
│   ├── Dispatchers/         # SmartcatEventDispatcher, ScolEventDispatcher, WorkOrderEventsDispatcher, ...
│   └── Handlers/            # grouped by source: Documents/, Projects/, Segments/, Users/, WorkOrders/
├── Contracts.Events/        # Kafka outbound event payloads (the published catalog)
├── Contracts/  ApiClient/   # HTTP DTOs + generated typed client (published NuGet)
├── Common/                  # concurrency helpers, Mongo utils, settings
├── Migrations/              # Migration-YYYY-N packs (Before/After) + Migration-Cleanup
└── Tests/  Testing.WebModule/
```

Сервисы, созданные из более нового шаблона .NET микросервиса, помещают слой API в `src/API/`
(в WOS это `src/API/ApiClient` и `src/API/Contract`; во FDA — `src/API/ApiClient` и
`src/API/Contracts`):

```text
src/API/
├── Api.Contracts/          # DTOs, enums, strongly-typed identifiers
├── Api.Contracts.Events/   # domain events published to Kafka
├── Api.Client/             # NSwag-generated client (DO NOT EDIT) + config + DI extension
└── GatewayModule/          # thin proxy controllers loaded by the public API gateway
```

**Две роли, один бинарник.** У сервиса есть роли `Web` (HTTP, Swagger) и `Processing` (Kafka consumers,
задачи, пересылка outbox). По умолчанию работают обе; Kubernetes их разделяет. Собственное описание PTS будет полезно на
интервью: «В первую очередь это event hub, а уже потом API. Почти каждое изменение состояния управляется событиями Kafka,
которые обрабатываются в роли Processing. Бизнес-логика живет в handlers консьюмеров и доменных
менеджерах, а не в controllers».

Dispatcher в PTS перечисляет, какие upstream события он обрабатывает:

```csharp
// project-tasks-service/src/ConsumerModule/Dispatchers/SmartcatEventDispatcher.cs
public class SmartcatEventDispatcher : DomainEventDispatcherBase
{
    public SmartcatEventDispatcher(IServiceProvider serviceProvider) : base(serviceProvider, "smartcat")
    {
    }

    protected override IEnumerable<Type> GetHandledEventTypes() =>
    [
        typeof(ProjectCreated),
        typeof(ProjectStatusChanged),
        typeof(DocumentTitleChanged),
        typeof(DocumentDeleted),
        typeof(DocumentWorkflowStageStatusChanged),
        typeof(SegmentProgressChangedEventV2),
        // ...
    ];
}
```

**Почему структура везде одинаковая.** Разработчик, знающий один сервис, может открыть любой другой и за секунды найти
controllers, handlers и миграции. Общая структура также позволяет платформе
(AppPlatform, следующий раздел) предоставлять каждому сервису те же фичи для hosting, config, outbox и задач.

**Частая ошибка.** Размещать бизнес-логику в controller или Kafka handler. Handlers должны быть
тонкими: перевести событие, вызвать доменный сервис. Именно поэтому handlers в PTS занимают по 5–10 строк
(см. раздел 10).

---

## 8. ModuleHosting и AppPlatform: общий фреймворк

**Концепция.** `Smartcat.AppPlatform` (вместе со `Smartcat.ModuleHosting`) — это внутренний фреймворк, на котором работают все
эти сервисы и монолит. Тебе не нужно писать `Program.cs` с нуля. Ты получаешь:

| Возможность | Пакет / тип | Глава |
|---|---|---|
| Система модулей: `ServiceProviderModule.Load(services, config)`, `AddController<T>()` | ModuleHosting | эта |
| Сборка host'а и роли: `IWebApplicationBuilderConfigurator`, `AppRole`, `--roles` | AppPlatform | эта |
| Многослойный JSON config с шаблонами | `AddDefaultTemplatedJsonFiles` | раздел 14 |
| Типизированные HTTP-клиенты: `HttpClientSettingsBuilder`, `IHttpConfigurable`, `BaseApiConfig` | HttpClientConfigurable | раздел 12 |
| Доменные события, outbox, Kafka consumers, DLQ | `Smartcat.DomainEvents`, `MessageQueuing` | 07 |
| Фоновые задачи: Ordinary / Singleton / Sticky, fairness, canary | `Smartcat.TaskProcessing` | 08 |
| Mongo persistence хелперы: `SafeCreateIndex`, `EnsureIndexAsync`, `[DefaultStorage]` | `Smartcat.MongoDBPersistence` | 09 |
| Миграции: пакеты, Before/After release | `Smartcat.DatabaseMigrations` | 09 |

Модуль — это класс с методом `Load`. Он похож на метод расширения `AddXxx()` в ASP.NET Core,
но это отдельный тип, который host загружает, когда ты указываешь его через `.Module<T>()`:

```csharp
public sealed class Module : ServiceProviderModule
{
    public override void Load(IServiceCollection services, IConfiguration configuration)
    {
        services.AddSingleton<IInvoiceService, InvoiceService>();
        services.AddSingleton<IInvoiceRepository, InvoiceRepository>();
    }
}
```

Host в PTS показывает, как эти части собираются вместе:

```csharp
// project-tasks-service/src/Service/Server.cs (abbreviated)
var host = webApplicationBuilderConfigurator
    .UseCommonConfigs()                  // layered JSON config
    .ConfigureModules(logger, options)   // .Module<T>() list, by role
    .BuildHost(logger, options)
    .ConfigureApiClients()               // HttpClientSettingsBuilder chain
    .Build();
await host.RunAsync();
```

**Зачем нужна внутренняя платформа.** Правильно реализовать outbox, retries, DLQ (dead-letter queue), миграции и task capture
сложно. Если каждая команда будет писать свое решение, ты получишь двадцать слегка отличающихся багов. Общая
платформа превращает сложные проблемы в конвенции. Цена этого — кривая обучения и апгрейды версий
во всех репозиториях (существует даже специальный агент для апгрейда версий ModuleHosting).

**Совет.** Если что-то выглядит как «магия» (handler, который запускается без регистрации в `Startup`, задача,
которая сама делает retry), ответ почти всегда кроется в AppPlatform. Поищи в исходниках пакета,
прежде чем добавлять свой собственный механизм.

---
## 9. Семь правил границ

Эти правила лежат в `smartcat/.claude/rules/bounded-contexts.md` и применяются к каждому изменению. Это самая важная часть этой главы. Выучи их по номерам.

### Правило 1. Одно изменение — один модуль

Перед редактированием разберись, в каком контексте `Features/*` ты находишься и кто им владеет. Изменение, которое расползается по нескольким модулям — это запашок в дизайне (design smell): остановись и подумай еще раз.

*Почему:* маленький радиус поражения, ревью проводит одна команда-владелец, единая точка для rollback.

*Частая ошибка:* правки в стиле «раз уж я тут» в соседнем модуле. Выноси их в отдельный MR или спроси команду-владельца.

### Правило 2. Модуль владеет своей моделью

Никогда не читай и не пиши во внутренние типы, сущности или коллекции Mongo другого модуля. Пересекай границу только через опубликованный контракт (`*.Contract` / `*.ApiClient`). Если конкретнее: из другой сборки получай данные контекста через его **`*Service`**, и никогда через его **`*Repository`**.

```csharp
// BAD: a WebModule service in another context reads the repository directly
internal sealed class TeamPageService
{
    private readonly IAccountUserRepository _accountUserRepository;   // another module's internals

    public TeamPageService(IAccountUserRepository accountUserRepository)
        => _accountUserRepository = accountUserRepository;
}

// GOOD: depend on the published application service
internal sealed class TeamPageService
{
    private readonly IAccountUserService _accountUserService;

    public TeamPageService(IAccountUserService accountUserService)
        => _accountUserService = accountUserService;
}
```

Именно такой случай всплыл на реальном ревью в монолите (MR 27065). *Почему:* репозиторий выставляет наружу структуру хранения. Сервис выставляет намерения и следит за соблюдением инвариантов владельца. Если ты читаешь репозиторий, владелец больше не сможет изменить схему так, чтобы ничего тебе не сломать, а ты в обход пропускаешь его правила (soft delete, права доступа, кеширование).

### Правило 3. Межмодульное взаимодействие = контракты или events, никакого общего состояния

Нужны данные другого контекста на пути чтения? **Подписывайся на его event и материализуй собственную read-модель.** Не делай синхронный join к его таблицам. В разделе 10 этот паттерн разобран полностью.

### Правило 4. Никаких циклов в зависимостях

A зависит от B *или* B от A, но никогда одновременно. **Никогда не делай синхронный вызов обратно в контекст, который уже живет как отдельный сервис.**

```mermaid
flowchart LR
    M[Монолит] -->|ApiClient call| P[PTS]
    P -. "ЗАПРЕЩЕНО: sync call обратно<br/>для обогащения ответа" .-> M
    M -->|events| K{{Kafka}} -->|events| P
```

*Почему:* цикл означает, что ни одна из сторон не может сделать deploy, отмасштабироваться или упасть по отдельности. Медленный монолит заставляет PTS тормозить, что, в свою очередь, делает монолит еще медленнее: классический каскадный сбой (cascading failure). В коде циклы также блокируют вынесение логики (extraction).

### Правило 5. Инварианты внутри aggregate, проверяются один раз

*Aggregate* — это кластер объектов, которые меняются вместе как единое целое, с одним корнем (root), который охраняет свои правила. Помещай правило внутрь aggregate, а не в каждый вызывающий код. И разделяй команды и запросы: **команды меняют состояние и генерируют доменные события (outbox); запросы никогда ничего не мутируют.**

```csharp
// BAD: every caller re-checks the rule (review-architecture A31)
if (task.Status == ProjectTaskStatus.Completed)
    throw new InvalidOperationException("Task is completed");
task.Deadline = newDeadline;

// GOOD: the aggregate guards itself and records what happened
public sealed class ProjectTask : DomainEntity
{
    public void ChangeDeadline(DateTime newDeadline)
    {
        if (Status == ProjectTaskStatus.Completed)
            throw new InvariantViolationException("Cannot change the deadline of a completed task");

        var oldDeadline = Deadline;
        Deadline = newDeadline;
        AddEvents(new ProjectTaskDeadlineChanged { TaskId = Id, OldDeadline = oldDeadline, NewDeadline = newDeadline });
    }
}
```

*Почему:* пятый клиент забудет сделать эту проверку. Одно место = один тест = одна истина.

### Правило 6. Независимое тестирование

Инъекция через конструктор (constructor injection), I/O скрыт за интерфейсами (seams), фейки на границе. «Если ты не можешь написать юнит-тест на изменение без того, чтобы поднять половину монолита, граница проведена неверно: чини границу». Смотри главу 10 (Юнит-тесты и интеграционное тестирование).

### Правило 7. Тонкие швы, никакого спекулятивного зацепления

Не добавляй кросс-модульные ссылки «для удобства». Не вводи абстракцию до её второго использования. «Структура утверждает границы; она никогда не предвосхищает их». Простыми словами: проводи границу, когда у тебя есть доказательства, что она реальна, а не потому, что она может когда-нибудь пригодиться.

### Лакмусовый тест STOP

Остановись и подумай еще раз, если изменение:

1. импортирует *внутренний* (internal) тип другого модуля;
2. добавляет синхронный вызов, который образует цикл;
3. позволяет запросу мутировать данные или команде возвращать богатые данные другого контекста;
4. шарит коллекцию или сущность между контекстами;
5. делает модуль нетестируемым в изоляции.

**Взгляд интервьюера.** Дай кандидату небольшой diff, который читает репозиторий другого модуля, и спроси: «Что ты скажешь на ревью?». Senior назовет правило и предложит использовать сервис. Ответ уровня Staff также задастся вопросом, *почему* в сервисе нет нужного им метода, и предложит добавить его в контракт или слушать event.
## 10. Downstream read models, наполняемые событиями

**Концепция.** *Read model* — это копия данных, сформированная под конкретный запрос. *Downstream* контекст читает события из *upstream* контекстов и обновляет свою собственную read model. Во время обработки запроса он никогда не ходит в upstream за данными. Именно так PTS получает имена документов, статусы проектов и прогресс по сегментам.

```mermaid
sequenceDiagram
    participant U as User
    participant CAT as Monolith (CAT)
    participant OB as Outbox (mqEvents)
    participant K as Kafka
    participant H as PTS DocumentTitleChangedHandler
    participant DB as PTS Mongo (Scopes)
    participant UI as Tasks tab

    U->>CAT: Rename document
    CAT->>CAT: Update document + AddEvents(DocumentTitleChanged)
    CAT->>OB: same Mongo write (atomic)
    OB-->>K: relay publishes event
    K-->>H: deliver (at least once)
    H->>DB: ScopeService.ChangeDocumentName(...)
    UI->>DB: GET tasks (PTS answers alone, no call to CAT)
```

В Smartcat обработчик делается тонким, как и должно быть:

```csharp
// project-tasks-service/src/ConsumerModule/Handlers/Documents/DocumentTitleChangedHandler.cs
internal class DocumentTitleChangedHandler : SentryEventHandler<DocumentTitleChanged>
{
    public DocumentTitleChangedHandler(IScopeService scopeService, ISentryProvider sentryProvider)
        : base(sentryProvider, SentryTeam.WorkflowExperience)
    {
        _scopeService = scopeService;
    }

    public override async Task Handle(DocumentTitleChanged evt, CancellationToken ct = default)
    {
        await _scopeService.ChangeDocumentName(evt.ProjectId, evt.Id, evt.Title, evt.Extension, ct);
    }

    private readonly IScopeService _scopeService;
}
```

Сервис обновляет каждый `Scope` этого документа с использованием оптимистичной блокировки (в главе 09 объясняется `UpdateWithOcc`) и, если нужно, генерирует собственные события в той же транзакции.

**Правила, которые добавляет PTS** (`project-tasks-service/.claude/rules/bounded-context.md`):

- **Никаких синхронных обратных связей (back-edge).** Во время обработки запроса PTS никогда не вызывает монолит, чтобы обогатить ответ.
- **Кросс-контекстные данные приходят через события в собственную read model PTS.**
- **Чужие поля, нужные только для отображения, остаются чужими.** Поля, которыми владеют другие контексты (например, стоимость и работы (jobs), которыми владеют биллинг и CAT), компонуются *выше* PTS, на фронтенде или в BFF (backend for frontend, тонкий слой API для конкретного UI), *после* запроса. Они никогда не джойнятся внутри.
- **Одна модель на контекст.** PTS сортирует, фильтрует и пагинирует только по тем полям, которыми владеет сам. Поле, которым PTS не владеет, не должно становиться ключом сортировки или фильтрации на hot path.

**Почему так.** Теперь read path локальный: один запрос к Mongo, никаких сетевых прыжков (network hop), никакой зависимости от того, жив ли монолит. Цена за это — **eventual consistency**: короткое время после переименования Tasks tab может показывать старое имя. Для заголовка документа это нормально. Для баланса или проверки прав это может не подойти, и тогда данные нужно читать напрямую у владельца, либо сама проверка должна жить там же, где владелец данных.

**Что ты должен обрабатывать при работе с событиями:**

| Проблема | Решение В Smartcat |
|---|---|
| Дубликаты (Kafka работает в режиме at-least-once) | Идемпотентные обработчики, дедупликация по `EventId` (`EventWithIdempotencyKeyBase`) |
| Порядок (Ordering) | `[MqEvent("name", nameof(OrderGroupProp))]` партиционирует по ключу, поэтому события одной сущности остаются по порядку |
| Потерянный паблиш после записи в БД | Outbox: события сохраняются в том же документе (`mqEvents`) и пересылаются позже |
| Обработчик постоянно падает | Своя DLQ на каждый обработчик; последующие сообщения по этому ключу ждут |
| Backfill при запуске новой read model | Миграция или разовая таска (one-shot task) копирует существующие данные; затем события поддерживают их в актуальном состоянии |

Глава 07 (Доменные события, паттерн outbox и Kafka) подробно разбирает каждую из этих строк.

**Частая ошибка.** Сортировка по чужому полю. Продукт просит «отсортировать задачи по стоимости». Стоимость (cost) — это поле биллинга. Если PTS сохранит копию и будет сортировать по ней, теперь PTS владеет вторым источником правды для стоимости, который придется вечно поддерживать в синхроне. Правильным решением часто будет отказаться (push back), либо скомпоновать и отсортировать небольшую страницу на стороне BFF, либо заставить биллинг публиковать отдельное событие, которое PTS будет готов забрать себе как *свое* поле.

**Совет.** Перед тем как добавить поле в read model, спроси себя: «будем ли мы по нему фильтровать или сортировать?». Если да, PTS должен владеть им. Если оно нужно только для отображения, компонуй его выше.

---

## 11. CQRS-lite: команды против запросов

**Концепция.** CQRS (command query responsibility segregation) разделяет запись и чтение на разные модели. Smartcat использует облегченную версию: не разные базы данных, а строгое правило, по которому **команды меняют состояние и публикуют события, запросы (queries) никогда ничего не мутируют, а команды не возвращают богатые данные из чужого контекста**.

```csharp
// Command: changes state, returns little (an id or nothing)
[HttpPost("{taskId}/deadline")]
public async Task<IActionResult> ChangeDeadline(Guid taskId, ChangeDeadlineRequest request, CancellationToken ct)
{
    await _projectTaskService.ChangeDeadline(taskId, request.Deadline, ct);
    return NoContent();
}

// Query: reads a projection, changes nothing
[HttpGet("{taskId}")]
public Task<ProjectTaskDto> Get(Guid taskId, CancellationToken ct)
    => _projectTaskQueries.Get(taskId, ct);
```

**Почему так.** Запросы, которые мутируют состояние, опасны: кэши, ретраи (retries), префетчинг (prefetching) и server-side rendering совершенно свободно дергают GET-эндпоинты. Команда, которая возвращает богатые данные из другого контекста, создает скрытую связность (coupling): теперь команда должна знать модель этого контекста.

**В Smartcat: реальная ловушка.** Документация на монолит предупреждает, что некоторые GET-запросы проектов несут в себе side effects: они сбрасывают бейджик «непросмотренные назначения (assignments)» вызывающего пользователя. Серверный рендеринг страницы проекта делает то же самое. Когда кто-то заменил один GET на более узкий, бейджик перестал сбрасываться, а тесты на проверку полей этого не заметили, потому что они сравнивали только *ответ*. Урок: «Когда меняешь один read-метод на другой, отследи, что старый GET *мутировал*, а не только то, что он возвращал». Направлением фикса стал `POST Projects/{id}/opened`, имеющий только side effect: это явная команда.

**Частая ошибка.** Добавлять «всего одно маленькое обновление» (таймстемп последнего просмотра, счетчик) в GET-запрос. Сделай это отдельной командой или событием.

---
## 12. Синхронные вызовы: публикуемый `ApiClient`

События — это стандартный способ передачи *потока* данных. Но иногда тебе нужен синхронный ответ: «создай этот work order прямо сейчас», «распарси этот файл». В таких случаях ты вызываешь другой сервис через его **NuGet-пакет `ApiClient`, сгенерированный с помощью NSwag**. И никогда через голый `HttpClient`.

**Шаг 1. Добавь ссылку на пакет** (у нас централизованное управление пакетами: версия живет в `Directory.Packages.props`, и никогда в `.csproj`):

```xml
<PackageReference Include="Smartcat.ProjectsService.ApiClient" />
```

**Шаг 2. Зарегистрируй его в цепочке `HttpClientSettingsBuilder`.** В монолите эта цепочка насчитывает около 60 клиентов:

```csharp
// smartcat/WebApplication/WebService/Modules.cs (abbreviated)
public static IStandardHostBuilder ConfigureApiClients(this IStandardHostBuilder standardHostBuilder)
{
    var builder = HttpClientSettingsBuilder.Create()
        .ConfigureScolApiClient()
        .ConfigureProjectTaskClient()
        .ConfigureFileManagementServiceApiClient()
        .ConfigureFeatureFlagServiceClient()
        .ConfigureFdaServiceClient()
        .ConfigureProjectsServiceClient();
        // ...
    return standardHostBuilder.ConfigureApiClients(builder);
}
```

**Шаг 3. Добавь конфиг с URL.** Имя секции должно совпадать с константой внутри пакета:

```json
{ "ProjectsServiceApi": { "url": "", "timeout": "00:00:30", "maxRetryCount": 10 } }
```

Затем переопредели `url` для каждого окружения. На стейджинге и в продакшене все сервисы делят один Kubernetes namespace, поэтому достаточно простого имени сервиса: `http://{service}-web/`. В локальной разработке ты используешь полное имя кластера или `localhost`.

**Шаг 4. Заинжекть интерфейс и обработай ошибки:**

```csharp
internal sealed class ProjectLookup : IProjectLookup
{
    private readonly IProjectsClient _projectsClient;

    public ProjectLookup(IProjectsClient projectsClient) => _projectsClient = projectsClient;

    public async Task<ProjectDto?> TryGet(ProjectId id, Guid workspaceId, CancellationToken ct)
    {
        try
        {
            return await _projectsClient.GetAsync(id, workspaceId, userId: Guid.Empty, ct);
        }
        catch (ProjectsServiceApiException ex) when (ex.StatusCode == 404)
        {
            return null;
        }
    }
}
```

**Как собирается пакет.** У сервиса есть `Api.Contracts` (DTO с XML-доками, enum-ами, строго типизированными ID), `Api.Contracts.Events` и `Api.Client`. NSwag генерирует по одному классу клиента и одному интерфейсу `I{Controller}Client` на каждый контроллер с настройкой `generateDtoTypes: false`, так что DTO берутся из `Api.Contracts`, а не генерируются заново. `Api.Client` встраивает контракты через `PrivateAssets="all"`, поэтому потребителю достаточно добавить всего один пакет. Сгенерированный `{Service}Client.cs` никогда не правится руками.

Строго типизированные идентификаторы предотвращают классический баг — передачу workspace id туда, где ожидался project id:

```csharp
[JsonConverter(typeof(ProjectIdJsonConverter))]
public readonly struct ProjectId : IEquatable<ProjectId>
{
    private readonly Guid _value;
    public ProjectId(Guid value) => _value = value;
    public Guid ToGuid() => _value;
    public bool Equals(ProjectId other) => _value == other._value;
    // + TypeConverter for route binding, registered in CustomTypeConverterRegistrar
}
```

**Контракты только расширяются.** Монолит не только потребляет, но и *публикует* пакеты `*.Contracts`, `*.ApiClient` и `*.MQEvents`. Меняй их только в сторону расширения: новые опциональные поля, новые эндпоинты. Никогда не переименовывай и не удаляй за один шаг. Реальный пример: монолит собирается с флагом `TreatWarningsAsErrors`, поэтому, если потребляемый `ApiClient` пометит метод атрибутом `[Obsolete]`, поднятие версии ломает сборку монолита.

**GatewayModule.** Весь публичный API-трафик проходит через Platform API Gateway. Сервис публикует пакет `GatewayModule` с тонкими прокси-контроллерами, которые читают `workspaceId` и `userId` из клеймов (claims) и перенаправляют запрос во внутренний клиент. Никакой бизнес-логики там нет.

**Почему не голый `HttpClient`.** Пакет дает тебе типизированные контракты, retry и timeout из конфига, заголовки аутентификации и единое место для изменений при развитии API. Голый вызов дублирует всё это и со временем начинает расходиться с оригиналом. Правило review-architecture A17 подсвечивает любой новый класс `*Client` или сырой `PostAsJsonAsync` на URL Smartcat, если для него уже есть сгенерированный SDK; правило A6 ругается на конфиг клиента, зарегистрированный в потребителе, а не поставляемый как extension-метод `AddXClient()` вместе с библиотекой.

**Частая ошибка.** Вызов сервиса синхронно внутри цикла (N+1 по HTTP, правило A20) или внутри обработчика Kafka без оглядки на retry: если вызов упадет, обработчик тоже упадет, событие уйдет в retry, и вызов повторится. Делай удаленную операцию идемпотентной.

---

## 13. Аутентификация между сервисами

**Концепция.** Внутренние вызовы аутентифицируются. Авторизация настраивается *внутри* extension-метода регистрации `ApiClient`; потребитель предоставляет только значения для конфига. Некоторые клиенты используют Basic auth с `appId` и `secretKey`:

```csharp
public class FileManagementApiConfig : BaseApiConfig
{
    public string AppId { get; set; } = string.Empty;
    public string SecretKey { get; set; } = string.Empty;
}
```

```json
{ "fileManagementApi": { "url": "http://file-management-service-web/", "appId": "my-service", "secretKey": "" } }
```

Вызовы из сервисов обратно во внутреннее API монолита используют выделенную интеграционную учетку (integration identity). Например, вызовы из PTS в монолит авторизуются записью `internalIntegration` в коллекции `Integration.ClientAuth` монолита; локально ты создаешь ее через init-миграции монолита.

**Правила.**
- Учетные данные (credentials) живут в секции API-конфига сервиса, и никогда в коде.
- Настоящие секреты никогда не попадают в базовый `common.json`. Продовые значения хранятся в секретах Kubernetes и подмешиваются в конфиг во время deploy (`STORED_IN_PRODUCTION_SECRET` — это плейсхолдер, который ты видишь в файлах).
- Принимающая сторона решает, *что* может делать вызывающий. Учетка сервиса — это не пользователь: передавай `workspaceId` и `userId` явно, если операция выполняется от лица пользователя, и проверяй права доступа на стороне владельца.

**Частая ошибка.** Относиться к валидным кредам сервиса так, будто «вызывающему можно всё». Глава 13 (Безопасный .NET-код) подробно разбирает проблемы с контролем доступа (broken access control).

---
## 14. Слои конфигурации

**Концепция.** Все сервисы используют слоистый JSON. Файлы, загружаемые позже, переопределяют более ранние. Три переменные окружения решают, какие именно файлы загружать: `ENV_GROUP` (`development`, `staging`, `production`, `testing`), `ENV_NAME` (`local`, `static`, `dynamic`, `europe`, `america`, `asia`, ...) и `ENV_NAMESPACE` (имя инстанса).

```text
1. .configurations/common.json                         <- BASE: the full schema
2. .configurations/{ENV_GROUP}/common.json
3. .configurations/{ENV_GROUP}/{ENV_NAME}/common.json  (and config.json)
4. .configurations/{ENV_GROUP}/{ENV_NAME}/{ENV_NAMESPACE}/config.json
5. development only: .configurations/development/override.dev.json  (git-ignored, from a template)
```

Файлы поддерживают шаблонизацию `${VARIABLE}`, что позволяет изолировать staging-окружения, делящие один кластер:

```json
{
  "storages": { "default": { "database": "${ENV_NAMESPACE}_my-service" } },
  "kafka":    { "namespace": "${ENV_NAMESPACE}." },
  "S3":       { "bucketNamespace": "${ENV_NAMESPACE}." }
}
```

Конфиг читается через `IConfiguration` и биндится к типизированным классам, как и в любом приложении на ASP.NET Core (смотри главу 05, ASP.NET Core):

```csharp
internal sealed class MyTaskProcessorConfig
{
    public required TimeSpan Delay { get; init; }
    public required int MaxTaskCount { get; init; }
    public int MaxRetryCount { get; init; } = 3;
}
```

**Правила (В Smartcat).**
- `common.json` — это **схема**: определяй там каждый ключ, даже с пустым значением.
- Файлы окружения переопределяют только то, что отличается. Файл для feature stage часто задает только префикс S3-бакета.
- `override.dev.template.json` коммитится в репозиторий; `override.dev.json` добавлен в gitignore.
- `replicationFactor` для Kafka равен 1 в dev/staging и 3 в production. Трейсинг Jaeger включен в pre-production и production.
- Новый ключ должен присутствовать во **всех трех production-регионах** (Europe, America, Asia). В каждом регионе есть свой кластер Mongo, брокеры Kafka и префикс S3.
- Helm values (`.helmchart/`) зеркалируют то же дерево папок и определяют группы подов (`web`, `processing`) с их ролями и репликами.

**Реальная локальная ловушка.** PTS и монолит общаются через Kafka. Локально `kafka.namespace` у PTS должен совпадать с монолитовским (`develop.<твое-имя>.`), иначе два сервиса будут использовать разные топики и молча никогда не увидят события друг друга.

**Частая ошибка.** Добавить ключ только в `development/common.json` и в тот production-файл, про который ты вспомнил. Сервис стартует в другом регионе с дефолтным значением, и никто этого не замечает, пока не придет клиент.

---

## 15. Feature flags

**Концепция.** Feature flags позволяют деплоить выключенный код, а затем включать его для конкретного workspace, организации или пользователя. В Smartcat флаг описывается классом **`FeatureDefinition`**, идентифицируется значением enum'а **`FeatureKey`** и хранится в Feature Flags Service.

```csharp
// Core/Core.Contract/FeaturesService/FeatureKeys.cs
public enum FeatureKey
{
    [FeatureName("Undefined")]
    Undefined = 1000,
    // ...
    [FeatureName("IsMyFeatureEnabled")]
    IsMyFeatureEnabled = 1234,   // next free id; must be unique
}

// Core/Core.Contract/FeaturesService/Definitions/MyFeatureDefinition.cs
public sealed class MyFeatureDefinition(IFeatureValueSerializer<bool> serializer)
    : FeatureDefinition<bool>(
        key: FeatureKey.IsMyFeatureEnabled,
        displayName: "My Feature",
        description: "What this feature does",
        type: FeatureType.Provisioned,
        defaultValue: false,
        serializer: serializer,
        featureGroup: "My Group");

// Core/Core.Module/Module.cs
serviceCollection.AddSingleton<FeatureDefinition, MyFeatureDefinition>();
```

Для фронтенда добавь свойство с тем же именем и типом в `FeatureValuesV2`; оно долетит до SPA через `AccountContext.featureValuesV2`.

**Типы.** `Provisioned` (включается/выключается вручную или по подписке), `Rollout` (постепенный rollout на всех, навсегда), `FeatureParameter` (enum или значение из конфига, которое расширяет другую фичу).

**Скоуп.** Определение (definition) ничего не знает про скоуп. Скоуп выбирает *метод сервиса*: `GetFeaturesForWorkspace`, `GetFeaturesForOrganization`, `GetFeaturesForUser` или `GetFeaturesForChainedEntities(orgId, wsId, userId)`, который резолвит цепочку organization -> workspace -> user, побеждает самый специфичный. `isVisibleInAdminPanel: false` прячет флаги уровня организации или пользователя со страницы администрирования workspace'а.

**Чтение: используй перегрузку с definition.**

```csharp
// BAD when the default may change: returns false for an absent value, ignoring the definition default
var on = features.IsFeatureOn(Features.MyFeature);

// GOOD: falls back to FeatureDefinition.GetDefaultValue()
var on = features.GetFeature<bool>(featureDefinitions[FeatureKey.IsMyFeatureEnabled]);
```

Это важно, когда на старте флаг равен `false`, а при релизе переключается в `true`: с `IsFeatureOn` те workspace'ы, у которых нет сохраненного значения, останутся выключенными ("off") навсегда.

**Заметки по архитектуре.**
- Флаги — это **сквозной стейт, которым владеет один контекст** (Feature Flags Service). Другие сервисы узнают об изменениях через события: в PTS есть `FeaturesEventsDispatcher`.
- Не делай снепшоты флагов из `HttpContext` в запись фоновой джобы (review-architecture A9). Сохраняй айдентити (`accountId`, `workspaceId`) и резолви флаги заново в фоновом контексте.
- Флаг — это еще и **инструмент миграции**: двухфазные rollout'ы (пишем в новое поле, затем читаем из него) часто используют флаг для второго шага. Смотри главу 09.
- У флагов есть цена: каждый из них удваивает количество путей для тестирования. Удаляй `Rollout` флаг, как только он раскатан на 100%.

---

## 16. Общий фронтенд-бандл

**Концепция.** Монолит собирает несколько Vue SPA приложений (`web`, `app`, `editor`, `admin`, `portal`) и раздает их. PTS раздает **тот же самый фронтенд-бандл**. Вызовы API на фронтенде **относительны origin'а в браузере**, поэтому один и тот же бандл, открытый на хосте монолита, вызывает монолит, а открытый на хосте PTS — вызывает PTS.

```mermaid
flowchart LR
    B[Тот же JS-бандл] -->|origin = monolith| M[Монолит роутит /api/...]
    B -->|origin = PTS| P[Явные роуты PTS]
```

**Почему это важно.** У PTS нет reverse proxy: это самостоятельный сервис с явными роутами. Если страница дергает эндпоинт, который есть только у монолита, запрос упадет при раздаче из PTS. Локально это объясняет баги в духе «работает на порту X, падает на порту Y». Именно поэтому «скомпоновать чужие display-поля поверх PTS» часто означает «сделать это на фронтенде»: UI запрашивает у PTS список тасок, а у контекста оунера — косты, и затем джоинит их прямо на экране.

TypeScript API-клиенты для фронтенда генерируются из бэкенд-контроллеров утилитой TSClientGen (атрибут `[TSModule]`). Изменение контракта на бэкенде проявляется как ошибка типов TypeScript после полной сборки бэкенда: полезная граница на этапе компиляции.

---

## 17. Инфраструктура

| Компонент | Роль в Smartcat | Заметки для design talk |
|---|---|---|
| **MongoDB** (replica set) | Основная база данных для всех сервисов; у каждого сервиса своя база | Транзакциям нужен replica set (PTS падает при старте на standalone `mongod`); чтения, терпящие лаг, идут на secondary-узлы |
| **Kafka** | Доменные события между сервисами, push в UI в реальном времени (поды SignalR консьюмят топик) | Доставка at-least-once, упорядочивание по ключу партицирования, топики с неймспейсами по окружениям |
| **Elasticsearch** | Полнотекстовый поиск, только монолит | Производный индекс: может пересобираться из Mongo, наполняется из событий или тасок |
| **S3** | Файловое хранилище | Неймспейс бакетов по окружениям и регионам; версионирование в production |

**Push в реальном времени работает через Kafka.** Чтобы запушить что-то в UI, ты **эмитишь событие**; под SignalR (`Core/Core.ConsumerModule.SignalR`) консьюмит топик и бродкастит всем. Ты не вызываешь SignalR прямо из Web-запроса. Это оставляет Web-поды stateless и позволяет SignalR скейлиться независимо.

**База данных на сервис.** Каждый сервис владеет своей базой Mongo. Интеграция через "общую базу данных" — это самый быстрый способ пересобрать распределенный монолит, и правило 2 запрещает это даже внутри самого монолита: коллекции модуля приватны.

---
## 18. Правила review, защищающие архитектуру

Границы выживают, только если review их защищает. Соответствующие правила из `review-architecture` и правила границ с указанием того, что именно они защищают:

| Правило | Строгость | Флаги (Flags) | Что защищает |
|---|---|---|---|
| Boundary rule 2 | STOP | Использование `*Repository`, сущности или коллекции другого Module | Владение моделью |
| Boundary rule 4 | STOP | Синхронный вызов, создающий цикл; обратный вызов в вынесенный сервис | Независимый deploy и изоляцию сбоев |
| A1 | BLOCKER | Один и тот же интерфейс с двумя разными lifetime; singleton потребляет scoped | Корректную композицию DI |
| A2 | MAJOR | Поведение зависит от неявной регистрации или порядка hosted-сервисов | Предсказуемый запуск |
| A6 | MAJOR | Конфиг клиента зарегистрирован в сборке консьюмера | Клиент принадлежит библиотеке |
| A9 | MAJOR | Состояние `HttpContext` захвачено в фоновый процесс | Флаги и идентичность заново резолвятся в правильном контексте |
| A16 | MAJOR | `IServiceProvider` инжектится в бизнес-логику (service locator) | Явные зависимости, тестируемость |
| A17 | MAJOR | Новый написанный вручную клиент при наличии сгенерированного SDK | Один контракт на сервис |
| A20 | MAJOR | N+1 вызовов на hot path | Latency |
| A21 | MAJOR | Неограниченный скан / эндпоинт со списком без лимитов | Стабильность при росте |
| A22 | MAJOR | Мутация нескольких документов без атомарности | Консистентность |
| A31 | MAJOR | Инвариант проверяется только на стороне вызывающего кода (caller) | Правило 5 |

A1 заслуживает примера в коде, потому что он компилируется и падает только под нагрузкой:

```csharp
// BAD: singleton captures a scoped dependency (review-architecture A1)
services.AddScoped<IRequestContext, RequestContext>();
services.AddSingleton<IInvoiceService, InvoiceService>(); // InvoiceService(IRequestContext ctx)

// GOOD: match lifetimes, or pass the needed values as method arguments
services.AddScoped<IInvoiceService, InvoiceService>();
```

A16, антипаттерн service locator:

```csharp
// BAD: hidden dependencies, impossible to see in the constructor
public InvoiceService(IServiceProvider sp) => _repository = sp.GetRequiredService<IInvoiceRepository>();

// GOOD
public InvoiceService(IInvoiceRepository repository) => _repository = repository;
```

**Совет.** Когда делаешь review, сначала проверяй *импорты* в diff'е. Новый `using` внутреннего неймспейса другой фичи — это самый быстрый сигнал о нарушении границ, который ты можешь найти.

---

## 19. Как говорить об этой архитектуре на system-design интервью

Ты можешь использовать Smartcat как свою историю, когда тебя просят «опиши систему, над которой работал» или «как бы ты спроектировал X». Выстрой ответ вокруг четырех компромиссов (tradeoffs).

### Консистентность

- Внутри одного aggregate: строгая консистентность (один документ Mongo или одна транзакция).
- Между контекстами: **согласованность в конечном счёте (eventual consistency)** через outbox и Kafka. Расскажи, что пользователь видит в этот промежуток (старое имя документа на секунду) и почему это приемлемо *для этих данных*.
- Назови гарантии, на которые ты опираешься: at-least-once delivery, идемпотентные обработчики, упорядочивание по ключу (per-key ordering), DLQ для битых сообщений. Назови сбой, который ты заложил в дизайн: «запись в базу прошла успешно, но publish упал» — это решается через outbox.
- Упомяни реконсиляцию (reconciliation): модели, питающиеся событиями, могут разъезжаться (упущенный корнер-кейс, баг). В PTS есть фоновая джоба (sweep), которая находит scope, чей прогресс изменился, но событие не было отправлено. Хорошие системы заранее планируют работу с таким разъезжанием (drift).

### Latency

- Синхронная цепочка умножает latency и сбои: если A вызывает B, который вызывает C, то p99 (99-й перцентиль задержки) для A будет хуже, чем для любого из них по отдельности.
- Read-модели, обновляемые событиями, делают путь чтения локальным. Ты переносишь работу со времени чтения на время записи.
- Там, где синхронный вызов необходим, используй типизированные клиенты с timeout и ограниченными retry, и никогда не делай вызовы в цикле.

### Автономия команд

- Границы следуют за командами (`CODEOWNERS`). Команда владеет своим контекстом (bounded context), своим релизом и своими алертами (теги `ResponsibleTeams` в контроллерах и обработчиках).
- Контракты версионируются и расширяются только инкрементно (additive). Синхронные изменения сразу в нескольких репозиториях (lockstep) — это исключение, и они делаются явно (через перекрестные ссылки в merge request).
- Модульный монолит дает автономию *кода*, а не *релиза*. Это главная причина, по которой контекст выносится в отдельный сервис.

### Эксплуатационные расходы (Operational cost)

- Каждый сервис добавляет свой pipeline, конфиги для трех production-регионов, дашборды, on-call дежурства, базу данных и апгрейды общей платформы.
- Общая платформа (AppPlatform) снижает эти расходы, но не убирает их полностью.
- Поэтому: выноси сервисы только при наличии четкой причины. Остальное оставляй как честные модули (Module).

### Краткий пример ответа

> «Ядро — это модульный монолит на внутренней платформе. Каждая фича — это bounded context, которым владеет одна команда, с опубликованным проектом контрактов и приватными внутренностями. Один бинарник запускается как несколько наборов подов в зависимости от роли (Role): Web, Processing, SignalR. Когда у контекста появляются другие потребности в масштабировании или другой темп релизов, мы выносим его по уже существующей границе в стиле strangler (паттерн задушения): сначала сервис забирает себе запись, затем его чтение становится локальной read-моделью, которая питается событиями монолита, а монолит оставляет у себя тонкий адаптер, вызывающий сгенерированный клиент сервиса. Мы никогда не позволяем новому сервису делать синхронные обратные вызовы в монолит; это создаст цикл. Цена за это — eventual consistency для отображаемых данных и эксплуатационные расходы на еще один сервис, именно поэтому мы не выносим всё подряд по умолчанию.»

**Взгляд интервьюера: вопросы (probes), которые разделяют уровни кандидатов.**

- «Что произойдет, если консьюмер Kafka в PTS упадет на час?» (Лаг вырастет; read-модель устареет; потери данных не будет, потому что offset не зафиксирован (commit); восстановление произойдет через повторное проигрывание. Сильные кандидаты упомянут мониторинг лага консьюмера и то, что при этом будет отображаться в UI.)
- «Продуктовая команда хочет сортировать задачи по стоимости. Что ты сделаешь?» (Вопрос о владении данными: смотри раздел 10.)
- «Почему бы просто не пошарить базу Mongo между монолитом и PTS?» (Связывание схемы и релизов, нет четкого владельца, невозможность реального выноса сервиса.)
- «Когда бы ты слил два сервиса обратно в один?» (Когда они всегда меняются вместе и постоянно общаются синхронно: граница проведена неверно.)

---

## В Smartcat: быстрая карта путей

| Что | Где |
|---|---|
| Composition root, группы ролей | `smartcat/WebApplication/WebService/Modules.cs` |
| RunProfile | `smartcat/WebApplication/WebService/Settings/RunProfile.cs` |
| Bounded contexts | `smartcat/Features/*` |
| Shared kernel | `smartcat/Core/` |
| Правила границ | `smartcat/.claude/rules/bounded-contexts.md` |
| Правила границ PTS | `project-tasks-service/.claude/rules/bounded-context.md` |
| Входящие события PTS | `project-tasks-service/src/ConsumerModule/Dispatchers/` |
| Исходящие события PTS | `project-tasks-service/src/Contracts.Events/` |
| Ключи и определения feature flag'ов | `smartcat/Core/Core.Contract/FeaturesService/` |
| Слои конфигурации | `.configurations/` в каждом репозитории |
| Владение | `CODEOWNERS` в каждом репозитории |

---
## Уголок собеседований

### В роли кандидата

**1. Что такое модульный монолит и чем он отличается от «большого комка грязи» (big ball of mud)?**
Хороший ответ включает:
- Один deployable-артефакт, но внутренние модули имеют явные, строгие границы (опубликованный контракт, скрытая реализация, приватные данные).
- Зависимости направлены в одну сторону; никаких циклов.
- Как это контролируется: ссылки между проектами (project references), правила ревью, ownership.

**2. Зачем компании оставлять монолит, если у неё уже есть микросервисы?**
Хороший ответ включает:
- У выноса кода есть цена; делай это в рамках контекста и только если есть веская причина (масштабирование, частота релизов, технологии).
- Паттерн Strangler («душитель»); монолит сохраняет у себя адаптеры.
- Честные границы позволяют держать оставшиеся модули готовыми к выносу.

**3. Что такое bounded context? Приведи пример, когда одно и то же слово означает разные вещи.**
Хороший ответ включает:
- Модель и словарь, которые консистентны в пределах своей границы.
- Пример: «task» как работа по переводу (в PTS) и как фоновая задача (в TaskProcessing).
- Маппинг на команды.

**4. На твоём read-пути нужны данные другой команды. Какие у тебя варианты?**
Хороший ответ включает:
- Консьюмить их события в свою собственную read-модель (предпочтительно для частых чтений).
- Ходить в их публичное API (для редких чтений или когда критически важна свежесть данных).
- Композиция на уровне выше (frontend/BFF), если данные нужны только для отображения.
- Никогда не читать их коллекции напрямую.

**5. Почему downstream-сервис никогда не должен синхронно вызывать upstream-сервис для обогащения ответа?**
Хороший ответ включает:
- Цикл: ни одна из сторон не может упасть или пройти deploy отдельно; каскадные задержки.
- Read-путь не должен зависеть от здоровья upstream-сервиса.
- Вместо этого — события плюс локальная read-модель.

**6. Как сделать read-модель, питающуюся событиями, корректной?**
Хороший ответ включает:
- Паттерн outbox на стороне продюсера; идемпотентные обработчики; гарантия порядка по ключу.
- Backfill для уже существующих данных; reconciliation при рассинхроне.
- DLQ и мониторинг лага консьюмера.

**7. Объясни CQRS-lite и баг, который этот подход предотвращает.**
Хороший ответ включает:
- Команды меняют состояние и публикуют события; запросы (queries) ничего не мутируют.
- GET-запросы вызываются кэшами, prefetch, SSR; мутирующий GET вызывает внезапные сайд-эффекты.
- И наоборот: замена мутирующего GET-запроса молча ломает сайд-эффект.

**8. Где место инвариантам и почему?**
Хороший ответ включает:
- Внутри метода aggregate, который меняет состояние.
- Единое место для тестов; вызывающий код не сможет забыть их проверить.
- Бросать доменную ошибку или возвращать типизированный результат.

**9. Как сервисы вызывают друг друга в Smartcat?**
Хороший ответ включает:
- Через сгенерированный NSwag NuGet-пакет ApiClient, общие Api.Contracts и регистрацию через HttpClientSettingsBuilder.
- Имя секции конфига должно совпадать; URL задаётся под каждое окружение.
- Типизированные исключения, строго типизированные ID, аддитивные изменения контрактов.

**10. Чем отличается конфигурация в разных окружениях?**
Хороший ответ включает:
- Многослойные JSON, побеждает последний загруженный, common.json выступает в роли схемы.
- Шаблонизация через `${ENV_NAMESPACE}` для изоляции.
- Секреты берутся из Kubernetes secrets; настроены все production-регионы.

**11. Как безопасно добавить фича-флаг?**
Хороший ответ включает:
- Ключ, definition, регистрация в DI, проперти на фронтенде.
- Scope (workspace / org / user / цепочка) и видимость.
- Читать через перегрузку с definition, чтобы дефолтное значение можно было менять; удалить, когда фича полностью раскатана.

**12. Что даёт загрузка модулей на основе ролей и в чём тут ловушка?**
Хороший ответ включает:
- Один бинарник, несколько сетов подов, независимое масштабирование под тип нагрузки.
- Незарегистрированные или неверно сгруппированные модули молча не загружаются.
- Нужно тестировать с реальным профилем.

**13. Ревьюер пишет: «этот MR затрагивает четыре папки `Features/*`». Что ты ответишь?**
Хороший ответ включает:
- Отнесусь к этому как к запаху дизайна (правило 1); проверю, можно ли разбить изменения.
- Если изменения действительно затрагивают разные контексты, буду использовать контракты или события между ними и попрошу владельца каждого кода сделать ревью.

**14. Когда ты бы вынес модуль в отдельный сервис? А когда не стал бы?**
Хороший ответ включает:
- Да: разная нагрузка, частота релизов, другая команда, другие технологии; если граница уже существует.
- Нет: модуль меняется вместе с остальными; потребуются синхронные вызовы в обе стороны; команда не потянет операционные издержки.

### В роли интервьюера

**Что спрашивать.** Начни широко: «Опиши архитектуру системы, которую ты хорошо знаешь. Где проходят границы и почему именно там?» Затем сузь фокус до одной границы и копай в её сторону.

**Вопросы для глубины.**
- «Что произойдёт с твоей read-моделью, если событие придёт дважды? В другом порядке? Не придёт вообще?»
- «Твоему сервису нужно поле, которым владеет другая команда, а продакт хочет по нему фильтровать. Что будешь делать?»
- «Как ты будешь менять опубликованный контракт, который используют пять других сервисов?»
- «Поды Processing твоего монолита тормозят. Как это повлияет на запросы в Web?»
- «Покажи мне цикл на этой диаграмме и расскажи, как бы ты его разорвал.»

**Зелёные флаги.**
- Говорит про ownership и команды, а не только про технологии.
- Называет цену каждого выбора (eventual consistency, операционные издержки).
- Отличает «потоки данных» (события) от «мне нужен ответ прямо сейчас» (синхронный вызов).
- Сам упоминает backfill и reconciliation, без наводящих вопросов.
- Отклоняет продуктовые требования, ломающие ownership, и предлагает альтернативу.

**Красные флаги.**
- «Микросервисы всегда лучше» или «монолиты не масштабируются».
- Общая база данных между сервисами как способ интеграции.
- Синхронные вызовы в обе стороны «с retry».
- Нет ответа на вопрос «что будет, если консьюмер упадёт?».
- Каждый сервис вызывает любой другой сервис.

**Рубрикатор оценок.**

| Уровень | Сигналы |
|---|---|
| Junior | Знает слова (микросервис, Kafka, REST). Описывает квадратики, а не границы. |
| Senior | Рисует чёткие границы с овнерами; правильно применяет события в противовес синхронным вызовам; знает про outbox и идемпотентность; на ревью замечает чтение из репозитория через чужую границу. |
| Staff | Рассуждает от структуры команд и частоты изменений; планирует путь миграции (strangler, characterization-тесты, backfill, reconciliation); оценивает издержки; отклоняет требования, предлагая альтернативу с сохранением ownership; закладывает в дизайн дрифт данных и отказы. |

---
## Упражнения

1. **Найди нарушение.** Новый класс в `Features/Marketplace/Marketplace.WebModule` принимает `IInvoiceRepository` из `Billing.Module` в своем конструкторе, чтобы показать неоплаченные счета на странице. Напиши комментарий для код-ревью (1–2 строки) и решение.

2. **Спроектируй read model.** PTS должен показывать *имя проекта* рядом с каждой задачей, и пользователи хотят фильтровать задачи по имени проекта. Спроектируй флоу: какие события, какие поля, какой индекс, что произойдет с существующими задачами.

3. **Разорви цикл.** PTS вычисляет «просрочена ли эта задача», и для этого ему нужен часовой пояс проекта, которым владеет монолит. Разработчик добавил `ISmartcatApiClient.GetProject()` внутрь обработчика запросов PTS. Предложи два дизайна получше и выбери один.

4. **Баг с Role.** Ты добавил `Smartcat.Quotes.ConsumerModule` в `configureWebModules`. Локально всё работает. На стейджинге котировки (quotes) никогда не обновляются после события проекта. Объясни почему.

5. **Дефолт флага.** Флаг `IsNewEditorEnabled` был создан с дефолтным значением `false`. При релизе команда меняет дефолтное значение в определении на `true`. Некоторые workspaces всё ещё видят старый редактор. Найди баг.

6. **Ответ на собеседовании.** За 3 минуты объясни интервьюеру, почему папка монолита `Features/ProjectTasks` всё ещё существует, хотя PTS владеет задачами проекта (project tasks).

<details>
<summary>Заметки к ответам</summary>

1. Комментарий: "Репозиторий Billing — это его внутренности (правило границ 2). Пожалуйста, завись от сервиса Billing из `Billing.Contract`." Решение: используй или добавь метод в `IInvoiceService`, выставленный в `Billing.Contract` (например, `GetUnpaidInvoiceSummaries(accountId)`). Если Marketplace читает это часто, подумай о том, чтобы вместо этого консьюмить события счетов Billing в read model для Marketplace.

2. Консьюми `ProjectCreated` и событие переименования проекта из диспетчера монолита. Храни `projectName` в задаче (PTS теперь *владеет* этой копией, потому что фильтрует по ней). Добавь индекс, который обслуживает фильтр, сначала tenant scope (например, `accountId, projectName`), и в репозиторий, и в миграцию BeforeRelease (глава 09). Заполни существующие задачи (сделай backfill) в миграции AfterRelease или в одноразовой задаче (one-shot task). Обработай дубликаты (идемпотентная запись) и порядок (событие несет id проекта в качестве ключа сортировки).

3. Вариант А: консьюми событие проекта, которое несет часовой пояс, и храни его в задаче; вычисляй просрочку локально. Вариант Б: храни дедлайны в UTC и позволь фронтенду рендерить их в часовом поясе пользователя, чтобы PTS вообще не нуждался в часовом поясе. Выбери Б, если «просрочена» — это чистое сравнение в UTC; выбери А, если PTS должен фильтровать по «просрочена по местному времени». В любом случае, удали синхронный вызов (правило 4).

4. На стейджинге Web и Processing — это отдельные поды. Модули ConsumerModule относятся к группе Processing, рядом с инфраструктурой обработки. Под Processing вообще не загружает этот модуль, поэтому обработчики не запускаются там, где ожидается обработка событий. У пода Web этот модуль есть, но, скорее всего, нет нужного ему хостинга консьюмеров; а даже если бы и был, работа с Kafka теперь конкурировала бы с HTTP-трафиком. Локально `FullWeb` загружает все роли, что скрывает баг. Решение: перемести модуль в `configureProcessingModules` и протестируй с `--profile Processing`.

5. Путь чтения (read path) использует `features.IsFeatureOn(...)`, который возвращает `false` для отсутствующего сохраненного значения и игнорирует дефолт из определения. Используй `features.GetFeature<bool>(featureDefinitions[key])`.

6. Папка — это адаптер (anti-corruption layer). Вызывающий код в монолите сохраняет свой интерфейс `IProjectTaskService`, тогда как реализация биндится на `ApiClient` из PTS. Это шаг в стиле strangler: вызывающий код не меняется, ответственность переехала. Папка также содержит обработчики консьюмеров и логику уведомлений, которые реагируют на события PTS внутри монолита. Она будет сжиматься по мере того, как всё больше вызывающего кода переходит напрямую на Contract сервиса.

</details>

---

## Итоги

- Smartcat — это **модульный монолит плюс вынесенные сервисы**. Сервисы уезжают по границам, которые уже существуют, в стиле strangler, а монолит оставляет тонкие адаптеры.
- `Features/*` — это **bounded contexts**, которыми владеют команды примерно 1:1 с `CODEOWNERS`.
- Структура фичи (Feature layout): `Contract` (публичный) / `Module` / `WebModule` / `TaskModule` / `ConsumerModule` / `Tests`. Остальные могут ссылаться только на `Contract`.
- `Modules.cs` регистрирует каждый модуль **вручную, по Role**. Незарегистрированные или неправильно сгруппированные модули тихо не загружаются. Один бинарник запускается как несколько наборов подов через `--profile`.
- **Семь правил**: один модуль на изменение; модуль владеет своей моделью (Service, а не Repository); контракты или события, никогда не делай shared state; никаких циклов и никаких обратных синхронных связей (sync back-edge); инварианты внутри aggregate; независимо тестируемые; тонкие швы (thin seams).
- Нижестоящие контексты (downstream) строят **read models, питаемые событиями (event-fed)**, и никогда не дергают upstream во время запроса. Чужие поля только для отображения собираются уровнем выше. Сортируй и фильтруй только по полям, которыми владеешь.
- **CQRS-lite**: команды меняют состояние и генерируют события; запросы никогда не мутируют.
- Синхронные вызовы (sync calls) идут через сгенерированный **`ApiClient`**, зарегистрированный в `HttpClientSettingsBuilder`, с секцией конфига на каждый сервис. Contracts меняются **только добавлением (additively)**.
- **Конфиг** — это слоистый JSON; `common.json` — это схема; настраивай все три продакшен-региона.
- **Фиче-флаги (Feature flags)**: `FeatureKey` + `FeatureDefinition` + DI; scope выбирается методом чтения; читай с перегрузкой через определение.

Колода Anki: anki/06-smartcat-architecture.txt
