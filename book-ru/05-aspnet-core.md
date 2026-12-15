<!-- src-sha256: 6e944eba611c -->
# 05. ASP.NET Core: хостинг, pipeline, DI, конфигурация, API

## Почему эта глава важна

Почти каждое собеседование на .NET backend включает блок по ASP.NET Core. Собеседующие используют его, чтобы проверить, понимаешь ли ты, что происходит между «пришел TCP-пакет» и «выполнился метод контроллера». Обычные темы — порядок middleware, время жизни в DI, options, логирование, `HttpClient` и аутентификация. Именно здесь прячутся реальные баги на проде: синглтон, который держит scoped-сервис, middleware не на своем месте, забытый `[Authorize]`, клиент, созданный через `new HttpClient()`. Эта глава глубоко разбирает фреймворк и показывает, как Smartcat строит архитектуру поверх него.

## Что ты сможешь делать

- Объяснять, как работают generic host, `WebApplication`, Kestrel и весь pipeline запроса, а также почему важен порядок для каждого встроенного middleware.
- Выбирать между middleware, фильтрами и endpoint-фильтрами, а также между контроллерами и minimal API.
- Регистрировать сервисы с правильным временем жизни, находить captive dependency на ревью и объяснять, почему `IServiceProvider` в бизнес-коде — это запах.
- Биндить и валидировать конфигурацию с помощью паттерна options, а также выбирать `IOptions`, `IOptionsSnapshot` или `IOptionsMonitor` под конкретную задачу.
- Писать безопасный код для исходящих HTTP-запросов с использованием `IHttpClientFactory`, timeout-ов и обработчиков устойчивости (resilience handlers).
- Читать код запуска сервиса в Smartcat (`Program.cs`, `Server.cs`, `Modules.cs`) и добавлять модуль, контроллер, настройку или API-клиент в правильное место.

---

## 1. Хостинг: generic host, WebApplication и Kestrel

### Концепция

Приложение ASP.NET Core — это **generic host** (`IHost`), который запускает набор hosted-сервисов. Один из таких сервисов — это веб-сервер. Хост управляет четырьмя вещами:

| Часть хоста | Что она тебе дает |
|---|---|
| Конфигурация (`IConfiguration`) | Многоуровневые настройки ключ/значение из JSON, переменных окружения, командной строки |
| DI-контейнер (`IServiceProvider`) | Все зарегистрированные сервисы |
| Логирование (`ILoggerFactory`) | Провайдеры, такие как консоль, NLog, OpenTelemetry |
| Жизненный цикл (`IHostApplicationLifetime`) | События запуска и остановки, graceful shutdown |

Начиная с .NET 6 обычной точкой входа является `WebApplication.CreateBuilder`. Это тонкая opinionated-обертка над generic host:

```csharp
var builder = WebApplication.CreateBuilder(args);   // конфиг + логирование + DI уже готовы

builder.Services.AddControllers();
builder.Services.AddProblemDetails();

var app = builder.Build();                          // DI-контейнер собирается здесь, теперь он read-only

app.UseExceptionHandler();
app.MapControllers();

app.Run();                                          // запускает Kestrel и блокирует поток до остановки
```

`builder.Build()` — это жесткая граница. До нее ты регистрируешь сервисы. После — настраиваешь pipeline. Нельзя добавлять сервисы после вызова `Build()`.

**Kestrel** — это кроссплатформенный веб-сервер внутри процесса. Он парсит HTTP/1.1, HTTP/2 и HTTP/3, управляет лимитами соединений и размером тела запроса, и превращает каждый запрос в `HttpContext`. В Kubernetes Kestrel обычно стоит за ingress или прокси, который терминирует TLS. Именно поэтому так важен `UseForwardedHeaders()`: без него `Request.Scheme` и IP-адрес клиента будут взяты от прокси, а не будут реальными.

### Зачем это нужно

Эта модель нужна тебе, чтобы отвечать на вопросы вроде «где происходит X?». Конфигурация читается до сборки сервисов. Сервисы собираются до того, как запустится pipeline. Hosted-сервисы стартуют до того, как Kestrel начнет принимать трафик (по умолчанию). Сигналы завершения работы идут через `IHostApplicationLifetime`.

### Частая ошибка

Вызов `builder.Services.BuildServiceProvider()` внутри `Program.cs`, чтобы «получить сервис пораньше». Это собирает **второй контейнер**. Синглтоны из него будут другими инстансами, отличающимися от тех, что в реальном приложении, и анализатор предупреждает об этом (ASP0000).

### Совет

Если во время регистрации тебе нужно значение из конфигурации, читай его из `builder.Configuration`, а не из сервиса. Если тебе нужен сервис при запуске, используй hosted-сервис или `app.Services` после вызова `Build()`.

---

## 2. Pipeline запроса и порядок middleware

### Концепция

Pipeline — это цепочка делегатов. Каждое middleware получает `HttpContext` и делегат `next`. Оно может выполнить работу до вызова `next`, вызвать `next`, сделать что-то после `next` или вообще не вызывать `next` (short-circuit). Порядок регистрации — это порядок выполнения на входе и обратный порядок на выходе.

```mermaid
flowchart LR
    K[Kestrel] --> EH[ExceptionHandler]
    EH --> HSTS[HSTS]
    HSTS --> HR[HttpsRedirection]
    HR --> SF[StaticFiles]
    SF --> R[Routing]
    R --> C[CORS]
    C --> AN[Authentication]
    AN --> AZ[Authorization]
    AZ --> RL[RateLimiter / OutputCache / custom]
    RL --> E[Endpoint: контроллер или minimal API]
```

Рекомендуемый порядок для API:

```csharp
var app = builder.Build();

if (!app.Environment.IsDevelopment())
{
    app.UseExceptionHandler();   // 1. самое внешнее: ловит всё, что ниже
    app.UseHsts();               // 2. добавляет заголовок Strict-Transport-Security
}

app.UseHttpsRedirection();       // 3. редирект http -> https
app.UseRouting();                // 4. выбирает endpoint, сохраняет его в HttpContext
app.UseCors();                   // 5. нужен endpoint (для политик на уровне endpoint-ов), до аутентификации
app.UseAuthentication();         // 6. собирает HttpContext.User из токена или куки
app.UseAuthorization();          // 7. читает метаданные [Authorize] endpoint-а + User
app.UseRateLimiter();            // 8. может использовать endpoint и пользователя для партиционирования
app.MapControllers();            // 9. конечное (terminal): выполняет endpoint
```

### Почему важна каждая позиция

| Middleware | Почему оно здесь | Что сломается при перемещении |
|---|---|---|
| `UseExceptionHandler` | Должно оборачивать всё, чтобы ловить исключения из всех последующих middleware | Исключения выше него вернут сырую 500 или сброшенное соединение |
| `UseHsts` | Только логика заголовков; чем раньше, тем лучше; не в Development | HSTS кешируется браузерами на localhost, откатить это больно |
| `UseRouting` | Выбирает endpoint; последующие middleware могут вызвать `GetEndpoint()` | CORS и авторизация не увидят метаданные endpoint-а |
| `UseCors` | Должно отвечать на preflight-запрос `OPTIONS` до того, как его отклонит аутентификация | Preflight получит 401, браузер заблокирует реальный вызов |
| `UseAuthentication` | Должно выполниться до всего, что читает `User` | `User` будет анонимным, поэтому `[Authorize]` всегда будет падать |
| `UseAuthorization` | После роутинга (нужны метаданные) и аутентификации (нужен пользователь) | До роутинга оно не увидит endpoint и разрешит вызов |
| Endpoint-ы | Конечные (Terminal) | Middleware, зарегистрированное после конечного, никогда не выполнится для совпавших роутов |

Примечание: `WebApplication` автоматически добавляет `UseRouting` в начало, а выполнение endpoint-ов — в конец, если ты не вызываешь их сам. Начиная с .NET 7, оно также добавляет middleware аутентификации и авторизации, когда эти сервисы зарегистрированы. Если ты вызываешь их явно, твой порядок выигрывает. На собеседовании скажи об этом, а затем добавь, что всё равно прописываешь порядок явно, чтобы его видел читатель кода.

### Частая ошибка

```csharp
// BAD: авторизация выполняется до аутентификации; User пустой, любой [Authorize] падает
app.UseAuthorization();
app.UseAuthentication();
```

```csharp
// BAD: обработчик исключений зарегистрирован поздно; исключения из middleware аутентификации пролетают мимо него
app.UseAuthentication();
app.UseExceptionHandler();
```

### Совет

Когда дебажишь, «почему этот запрос получает ошибку 401/404/CORS», сначала нарисуй pipeline. Большинство таких багов — это баги порядка, а не логики.

---
## 3. Пишем кастомный middleware: convention против IMiddleware

### Концепция

Есть три способа написать middleware.

**Инлайн** через `app.Use`:

```csharp
app.Use(async (context, next) =>
{
    var started = Stopwatch.GetTimestamp();
    await next(context);
    var elapsed = Stopwatch.GetElapsedTime(started);
    context.RequestServices.GetRequiredService<ILogger<Program>>()
        .LogInformation("Request {Path} took {ElapsedMs} ms", context.Request.Path, elapsed.TotalMilliseconds);
});
```

**Класс по соглашению (convention-based)**: публичный конструктор с `RequestDelegate` и метод `Invoke`/`InvokeAsync`.

```csharp
public sealed class CorrelationIdMiddleware
{
    private const string HeaderName = "X-Correlation-Id";
    private readonly RequestDelegate _next;

    public CorrelationIdMiddleware(RequestDelegate next) => _next = next;   // created ONCE

    // Scoped services go here, not in the constructor
    public async Task InvokeAsync(HttpContext context, ICorrelationContext correlation)
    {
        var id = context.Request.Headers[HeaderName].FirstOrDefault() ?? Guid.NewGuid().ToString("N");
        correlation.Set(id);
        context.Response.Headers[HeaderName] = id;
        await _next(context);
    }
}

app.UseMiddleware<CorrelationIdMiddleware>();
```

**Через фабрику (factory-based)** с `IMiddleware`:

```csharp
public sealed class TenantMiddleware : IMiddleware
{
    private readonly ITenantResolver _resolver;   // can be scoped

    public TenantMiddleware(ITenantResolver resolver) => _resolver = resolver;

    public async Task InvokeAsync(HttpContext context, RequestDelegate next)
    {
        await _resolver.ResolveAsync(context);
        await next(context);
    }
}

builder.Services.AddScoped<TenantMiddleware>();   // REQUIRED, or UseMiddleware throws at runtime
app.UseMiddleware<TenantMiddleware>();
```

| | Convention-based | `IMiddleware` |
|---|---|---|
| Время жизни инстанса | Один инстанс на всё приложение (по сути singleton) | Резолвится из DI на каждый запрос, с тем временем жизни, которое ты зарегистрировал |
| Scoped зависимости | Только как параметры `InvokeAsync` | Можно в конструкторе |
| Регистрация в DI | Не нужна | Обязательна |
| Контракт во время компиляции | Нет (рефлексия по имени метода) | Интерфейс |

### Почему

Конструктор в convention-based подходе выполняется один раз. Если ты передашь туда scoped сервис, то получишь captive dependency (запертую зависимость, раздел 7). Это самый частый баг с middleware на ревью.

### Частая ошибка

```csharp
// BAD: DbContext/unit-of-work is scoped, but this constructor runs once for the whole app
public AuditMiddleware(RequestDelegate next, IUnitOfWork unitOfWork) { ... }
```

В окружении Development валидация скоупов бросит исключение при старте. В Production это может молча работать, используя один root-scope инстанс, который будет шариться между всеми запросами.

### Совет

Прерывай выполнение (short-circuit) рано и дешево. Если middleware отклоняет запрос (например, 413 из-за слишком большого body), он должен делать это до того, как начнет что-либо читать.

---

## 4. Endpoint routing, контроллеры и minimal APIs

### Концепция

Endpoint routing разделяет **мэтчинг** (`UseRouting`) и **выполнение** (собственно endpoint в самом конце).
Endpoint — это `RequestDelegate` плюс метаданные (`[Authorize]`, CORS policy, rate limit policy, OpenAPI инфа). И контроллеры, и minimal APIs в итоге создают endpoints.

Шаблоны роутов поддерживают constraints (ограничения):

```csharp
[HttpGet("projects/{projectId:guid}/tasks/{taskId:guid}")]
```

Constraint нужен для **мэтчинга**, а не для валидации. Если constraint не выполняется, ты получишь 404, а не 400.

**Контроллеры**:

```csharp
[ApiController]
[Route("api/projects")]
[Authorize]
public sealed class ProjectsController : ControllerBase
{
    private readonly IProjectService _projects;

    public ProjectsController(IProjectService projects) => _projects = projects;

    [HttpGet("{id:guid}")]
    public async Task<ActionResult<ProjectDto>> Get(Guid id, CancellationToken ct)
    {
        var project = await _projects.FindAsync(id, ct);
        return project is null ? NotFound() : project;
    }
}
```

**Minimal APIs**:

```csharp
var projects = app.MapGroup("/api/projects").RequireAuthorization();

projects.MapGet("/{id:guid}", async Task<Results<Ok<ProjectDto>, NotFound>> (
        Guid id, IProjectService service, CancellationToken ct) =>
    await service.FindAsync(id, ct) is { } project
        ? TypedResults.Ok(project)
        : TypedResults.NotFound());
```

| | Контроллеры | Minimal APIs |
|---|---|---|
| Структура | Классы, атрибуты, соглашения | Лямбды или статические методы, route groups |
| Фильтры | Полноценный пайплайн фильтров MVC | Endpoint фильтры (`IEndpointFilter`, .NET 7+) |
| Валидация | Автоматические 400 благодаря `[ApiController]` | В .NET 10 встроенный `AddValidation()`; до этого — вручную или через фильтр |
| Производительность | Хорошая | Чуть меньше overhead; лучше поддерживает Native AOT |
| Большие команды, много эндпоинтов | Привычно, легко искать | Требует дисциплины (extension методы под каждую фичу) |
| Генерация кода (NSwag клиенты) | Зрелая | Работает, используй `TypedResults` для точных схем |

### Почему

На собеседованиях не хотят слышать «minimal APIs лучше». Хотят услышать про компромиссы (tradeoffs): minimal APIs требуют меньше церемоний и дают меньший overhead; контроллеры дают более богатую модель фильтров и структуру, к которой привыкли многие команды. Оба подхода работают поверх одного и того же routing и используют одни и те же middleware.

### Частая ошибка

Возвращать `IResult` из minimal APIs без указания типов. В таком случае OpenAPI не сможет описать ответ. Используй `TypedResults` и `Results<T1, T2>`, чтобы схема была известна во время компиляции.

### Совет

**В Smartcat** большинство API сервисов — это контроллеры (они питают генерацию NSwag клиентов), тогда как `smartcat-ai-agents` также мапит minimal-style эндпоинты (`MapAGUI`, `MapMcp`) для streaming протоколов. Оба подхода отлично живут в одном приложении без конфликтов.
## 5. Фильтры против middleware

### Концепция

Фильтры выполняются **внутри** action pipeline в MVC, после того как выбран endpoint и контроллер. Они имеют доступ к концепциям MVC: `ActionArguments`, `ModelState`, `IActionResult`.

```mermaid
flowchart TB
    A[Authorization-фильтры] --> R[Resource-фильтры]
    R --> MB[Model binding + валидация]
    MB --> AF[Action-фильтры: до]
    AF --> ACT[Action-метод]
    ACT --> AF2[Action-фильтры: после]
    AF2 --> EF[Exception-фильтры, если выше было брошено исключение]
    EF --> RF[Result-фильтры: до]
    RF --> RES[Выполнение результата]
    RES --> RF2[Result-фильтры: после]
```

| Тип фильтра | Типичное применение |
|---|---|
| Authorization (`IAuthorizationFilter`) | Сегодня используется редко; лучше применять политики (policies) |
| Resource (`IResourceFilter`) | Прерывание (short-circuit) до model binding (кэширование, feature gate) |
| Action (`IAsyncActionFilter`) | Обертка вокруг action: транзакции, проверки аргументов, замеры времени |
| Exception (`IExceptionFilter`) | Маппинг исключений из action в результат (только в MVC) |
| Result (`IResultFilter`) | Изменение результата: заголовки, конверт (envelope) ответа |

Exception-фильтры ловят исключения из model binding, action-фильтров и самого action. Они **не** ловят исключения, брошенные во время выполнения результата или в middleware. Глобальная обработка исключений — это задача middleware (раздел 17).

```csharp
internal sealed class TransactionFilter : IAsyncActionFilter
{
    private readonly IDatabaseHelper _database;

    public TransactionFilter(IDatabaseHelper database) => _database = database;

    public Task OnActionExecutionAsync(ActionExecutingContext context, ActionExecutionDelegate next) =>
        _database.WithTransaction(async (_, _) =>
        {
            var executed = await next();
            if (executed.Exception is not null)
                ExceptionDispatchInfo.Throw(executed.Exception);   // rethrow so the transaction aborts
        });
}
```

Это упрощенная версия реального фильтра из `project-tasks-service/src/WebModule/ActionFilters/TransactionFilter.cs`.

### Что выбрать

| Потребность | Что использовать |
|---|---|
| Применяется к каждому запросу, включая статику, health checks, 404 | Middleware |
| Нужен доступ к `ActionArguments`, `ModelState` или инстансу контроллера | Action-фильтр |
| Нужно применять только к некоторым action, помеченным атрибутом | Фильтр (или метаданные endpoint, которые читает middleware) |
| Minimal API endpoint | Endpoint-фильтр |

### Частая ошибка

Фильтры с зависимостями, применяемые в виде атрибутов `[MyFilter]`. Атрибуты не поддерживают constructor injection. Используй `[ServiceFilter(typeof(MyFilter))]` (фильтр должен быть зарегистрирован), `[TypeFilter]` или `IFilterFactory`. Также обрати внимание на `IsReusable`: если `true`, фреймворк может закэшировать инстанс, поэтому он не должен хранить состояние конкретного запроса.

### Совет

Фильтр транзакций возвращает исключение из action через `ExceptionDispatchInfo.Throw`, а не через `throw executed.Exception`. Это сохраняет исходный stack trace.

---

## 6. Model binding и валидация

### Концепция

Model binding мапит HTTP-запрос на параметры action. Источники: route, query, header, body, form, сервисы. С атрибутом `[ApiController]` источники выводятся автоматически: сложные типы берутся из body, простые — из route или query, а зарегистрированные сервисы — из DI.

`[ApiController]` также дает:

1. **Автоматический 400**: если `ModelState` невалиден, action не выполняется. В ответе возвращается `ValidationProblemDetails` (problem details по RFC 9457, ранее RFC 7807):

   ```json
   {
     "type": "https://tools.ietf.org/html/rfc9110#section-15.5.1",
     "title": "One or more validation errors occurred.",
     "status": 400,
     "errors": { "Name": ["The Name field is required."] }
   }
   ```

2. Обязательное использование attribute routing.
3. Статус-коды ошибок (`NotFound()` и т.д.) превращаются в problem details, если используется `AddProblemDetails`.

Валидация через data annotations:

```csharp
public sealed class CreateProjectRequest
{
    [Required, MaxLength(255)]
    public string Name { get; init; } = string.Empty;

    [Range(1, 100)]
    public int MaxAssignees { get; init; }
}
```

**FluentValidation** часто применяется для правил, которые не ложатся на атрибуты (зависимости между полями, асинхронные проверки). Старый интеграционный пакет для авто-валидации объявлен устаревшим (deprecated). Рекомендуемый подход — вызывать валидатор явно или из фильтра:

```csharp
public sealed class CreateProjectValidator : AbstractValidator<CreateProjectRequest>
{
    public CreateProjectValidator()
    {
        RuleFor(x => x.Name).NotEmpty().MaximumLength(255);
        RuleFor(x => x.MaxAssignees).InclusiveBetween(1, 100);
    }
}

[HttpPost]
public async Task<IActionResult> Create(
    CreateProjectRequest request, IValidator<CreateProjectRequest> validator, CancellationToken ct)
{
    var result = await validator.ValidateAsync(request, ct);
    if (!result.IsValid)
        return ValidationProblem(new ValidationProblemDetails(result.ToDictionary()));

    ...
}
```

### Почему

Валидация на границе системы не пускает невалидные данные в домен. Но она не является границей безопасности для проверки **принадлежности** (ownership). Синтаксически корректный `projectId` всё ещё может принадлежать чужому workspace. Проверки прав владения должны происходить в сервисе, уже после загрузки ресурса (см. главу 13 (Secure .NET code)).

### Частая ошибка

Брать идентификатор актора из body:

```csharp
// BAD: the caller decides who "updated" the record
public sealed class UpdateTaskRequest { public Guid UpdatedByUserId { get; init; } ... }
```

Берём его из `User` (аутентифицированного principal'а). Это правило ревью S20.

### Совет

Строго типизированным идентификаторам (`ProjectId`, оборачивающим `Guid`) нужен `TypeConverter` для биндинга из route и JSON-конвертер для body. В Smartcat контракты API следуют этому правилу (`backend-smartcat-api-contracts-client`).
## 7. Dependency injection в деталях

### 7.1 Время жизни

| Lifetime | Один экземпляр на | Типичное применение |
|---|---|---|
| Singleton | Приложение | Stateless-сервисы, кэши, клиенты, мониторы настроек (options monitors) |
| Scoped | Scope (один HTTP-запрос по умолчанию) | Unit of work, контекст запроса, данные пользователя на время запроса |
| Transient | Каждое разрешение (resolution) зависимости | Легковесные stateless-хелперы |

Главное правило: **сервис не должен зависеть от сервиса с более коротким временем жизни.**

### 7.2 Захваченная зависимость (правило ревью A1)

```csharp
builder.Services.AddScoped<IRequestContext, RequestContext>();
builder.Services.AddSingleton<IPriceCalculator, PriceCalculator>();

public sealed class PriceCalculator : IPriceCalculator
{
    private readonly IRequestContext _context;   // BAD: захвачено из первого запроса навсегда

    public PriceCalculator(IRequestContext context) => _context = context;
}
```

Singleton создается один раз. Он получает scoped экземпляр, который существует в этот момент, и оставляет его у себя.
Каждый последующий запрос будет видеть пользователя, workspace или культуру из первого запроса. Этот код скомпилируется, пройдет unit-тесты и упадет только под реальным трафиком. Это еще и уязвимость (security bug), если захваченное состояние — это tenant id.

Как обнаружить:

- В окружении Development по умолчанию включены `ValidateScopes` и `ValidateOnBuild`. Ошибка выглядит так: "Cannot consume scoped service 'X' from singleton 'Y'".
- Включай их и в тестах тоже:

```csharp
builder.Host.UseDefaultServiceProvider(o =>
{
    o.ValidateScopes = true;
    o.ValidateOnBuild = true;
});
```

Другие формы того же бага, которые перечислены в правиле ревью A1:

- Один и тот же интерфейс зарегистрирован с двумя разными lifetime в двух местах.
- Использование `IHttpContextAccessor` в singleton, который также вызывается background-воркерами: в background thread нет никакого `HttpContext`.
- Transient `IDisposable` разрешен (resolved) из корневого провайдера: корень удерживает его до остановки приложения. Это утечка памяти.

Как исправить (в порядке предпочтения): сделай потребителя scoped; передай значение как параметр метода; заинжекть `IServiceScopeFactory` и создавай scope на каждый unit of work (7.4).

### 7.3 Service locator (правило ревью A16)

```csharp
// BAD: скрывает зависимости, падает в runtime, а не при запуске
public sealed class InvoiceService
{
    private readonly IServiceProvider _provider;
    public InvoiceService(IServiceProvider provider) => _provider = provider;

    public Task Send(Guid id) => _provider.GetRequiredService<IMailer>().Send(id);
}
```

Почему это плохо:

- Конструктор больше не говорит тебе, что нужно классу.
- Отсутствующие регистрации падают при вызове, а не при проверке `ValidateOnBuild`.
- Тестам приходится собирать реальный контейнер или делать fake для `IServiceProvider`.
- Ошибки lifetime сложнее заметить.

Использовать `IServiceProvider` нормально в коде composition-root, в фабриках (классы с суффиксом `*Factory`) и при запуске hosted service. Во всех остальных случаях инжекть саму зависимость или заинжекть `IServiceScopeFactory` с коротким doc-комментарием, объясняющим причину.

### 7.4 IServiceScopeFactory в background-сервисах

`BackgroundService` — это singleton. Чтобы использовать scoped-сервисы, создавай scope на каждый unit of work:

```csharp
public sealed class OutboxPublisher : BackgroundService
{
    private readonly IServiceScopeFactory _scopeFactory;
    private readonly ILogger<OutboxPublisher> _logger;

    public OutboxPublisher(IServiceScopeFactory scopeFactory, ILogger<OutboxPublisher> logger)
    {
        _scopeFactory = scopeFactory;
        _logger = logger;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(1));
        while (await timer.WaitForNextTickAsync(stoppingToken))
        {
            await using var scope = _scopeFactory.CreateAsyncScope();
            var outbox = scope.ServiceProvider.GetRequiredService<IOutboxRepository>();
            await outbox.PublishPendingAsync(stoppingToken);
        }
    }
}
```

Один scope на итерацию означает свежий unit of work каждый раз и корректный disposal для scoped-ресурсов.

### 7.5 Keyed-сервисы (.NET 8)

```csharp
builder.Services.AddKeyedSingleton<IStorage, S3Storage>("s3");
builder.Services.AddKeyedSingleton<IStorage, LocalStorage>("local");

public sealed class ExportService([FromKeyedServices("s3")] IStorage storage) { ... }

var agent = app.Services.GetRequiredKeyedService<AIAgent>(RuntimeAgentKeys.Smartcat);
```

Используй ключи, когда у тебя есть несколько реализаций одного интерфейса, и потребитель должен выбрать одну из них.
smartcat-ai-agents использует keyed-регистрации `AIAgent` и мапит каждую на свой маршрут (`src/Service/AgentEndpoints.cs`).

### 7.6 Порядок регистрации, TryAdd и множественные регистрации

- `GetService<T>()` возвращает **последнюю** регистрацию `T`.
- `IEnumerable<T>` возвращает **все** регистрации в порядке их добавления.
- `TryAddSingleton<T, TImpl>()` добавляет регистрацию только если для `T` ее еще нет. Библиотеки используют это, чтобы приложение могло переопределить поведение по умолчанию, зарегистрировав свою реализацию первой.
- `TryAddEnumerable(ServiceDescriptor.Singleton<IValidator, A>())` добавляет регистрацию, только если именно этого типа реализации еще нет в списке. Используй это для списков плагинов, чтобы двукратный вызов метода расширения для регистрации не добавлял дубликаты.
- `Replace(...)` заменяет регистрацию; `RemoveAll<T>()` удаляет все. Это используется в тестах.

```csharp
public static IServiceCollection AddBilling(this IServiceCollection services)
{
    services.TryAddSingleton<IClock, SystemClock>();                        // приложение может переопределить
    services.TryAddEnumerable(ServiceDescriptor.Singleton<IInvoiceRule, VatRule>());
    return services;
}
```

Правило ревью A2 гласит: если порядок меняет поведение, и ничто не документирует и не гарантирует этот порядок, отметь это и спроси «что гарантирует такой порядок?».

### Частая ошибка

Типизированный `HttpClient`, заинжекченный в singleton. Типизированные клиенты имеют lifetime transient. Singleton оставляет у себя один экземпляр и его хендлер навсегда, поэтому изменения DNS никогда не будут применены (раздел 10).

### Совет

Когда ты ревьюишь DI, выпиши каждый вызов `Add*` и нарисуй стрелочки от потребителя к зависимости. Любая стрелочка от более длинного lifetime к более короткому — это находка (finding).

---
## 8. Конфигурация и опции

### 8.1 Слои

Конфигурация — это стек провайдеров. Каждый следующий провайдер переопределяет ключи из предыдущего. Дефолтный стек для `WebApplication.CreateBuilder`:

1. `appsettings.json`
2. `appsettings.{Environment}.json`
3. User secrets (только для Development)
4. Переменные окружения (`Storage__Default__Port` мапится в `Storage:Default:Port`)
5. Аргументы командной строки

Ключи регистронезависимы. Массивы представлены ключами с индексами (`Servers:0`, `Servers:1`). Этот последний факт объясняет классический сюрприз: файл-переопределение с более коротким массивом **не** удаляет лишние элементы базового массива, потому что индекс `2` из базового файла никуда не делся.

«В Smartcat» сервисы заменяют `appsettings.json` на папку `.configurations/` (см. «В Smartcat» ниже).

### 8.2 Паттерн Options

```csharp
public sealed class ExportOptions
{
    public const string SectionName = "export";

    [Required, Url]
    public string StorageUrl { get; init; } = string.Empty;

    [Range(1, 64)]
    public int MaxParallelism { get; init; } = 4;

    public TimeSpan Timeout { get; init; } = TimeSpan.FromSeconds(30);
}

builder.Services
    .AddOptions<ExportOptions>()
    .BindConfiguration(ExportOptions.SectionName)
    .ValidateDataAnnotations()
    .ValidateOnStart();   // fail at startup, not at the first request
```

| Интерфейс | Время жизни | Обновляется при изменении | Когда использовать |
|---|---|---|---|
| `IOptions<T>` | Singleton | Нет, значение фиксируется после первого чтения | Большинство настроек |
| `IOptionsSnapshot<T>` | Scoped | Да, один раз на запрос/scope | Консистентность в рамках запроса; именованные опции |
| `IOptionsMonitor<T>` | Singleton | Да, `CurrentValue` + `OnChange` | Singleton-классы и фоновые сервисы, которые должны видеть изменения |

`IOptionsSnapshot<T>` нельзя заинжектить в singleton: он scoped, так что получится captive dependency.

Для правил, которые нельзя выразить через data annotations, реализуй `IValidateOptions<T>`:

```csharp
internal sealed class ExportOptionsValidator : IValidateOptions<ExportOptions>
{
    public ValidateOptionsResult Validate(string? name, ExportOptions options) =>
        options.Timeout <= TimeSpan.Zero
            ? ValidateOptionsResult.Fail("export:timeout must be positive")
            : ValidateOptionsResult.Success;
}

builder.Services.AddSingleton<IValidateOptions<ExportOptions>, ExportOptionsValidator>();
```

В .NET 8 также появился source-generated валидатор (`[OptionsValidator]` на partial-классе), который избегает рефлексии и работает с Native AOT.

### 8.3 Правила ревью S10 и S17

- **S10**: бизнес-классы принимают `IOptions<TConfig>`, а не сырой `IConfiguration`. Сырая конфигурация скрывает, какие именно ключи нужны классу, лишена типов и не может быть провалидирована при старте.
- **S17**: секреты и криптографический конфиг должны валидироваться при старте (`ValidateOnStart`). Отсутствующий ключ шифрования должен останавливать pod во время deploy, а не валить первый клиентский запрос в 3 часа ночи.

```csharp
// BAD (S10): stringly-typed, unvalidated, hidden dependency
public sealed class Exporter(IConfiguration configuration)
{
    private readonly int _parallelism = int.Parse(configuration["export:maxParallelism"]!);
}

// GOOD
public sealed class Exporter(IOptions<ExportOptions> options)
{
    private readonly ExportOptions _options = options.Value;
}
```

### Частая ошибка

Читать `options.Value` в конструкторе singleton-объекта и ждать hot reload. `IOptions<T>` никогда не обновляется. Если оператор должен менять значение без redeploy, используй `IOptionsMonitor<T>` и читай `CurrentValue` прямо в месте использования.

### Совет

Задавай каждой настройке безопасное дефолтное значение прямо в коде **и** определяй его в базовом файле конфига. Дефолт в коде защитит тебя от отсутствующей секции, а базовый файл задокументирует схему.

---

## 9. Логирование

### Концепция

`ILogger<T>` — это абстракция. Провайдеры (консоль, NLog, Serilog, OpenTelemetry) пишут сам лог. Категория — это имя типа, поэтому в конфиге можно фильтровать по пространству имен.

**Структурированное логирование с шаблонами сообщений**:

```csharp
// GOOD: template + arguments; "ProjectId" becomes a searchable field
_logger.LogInformation("Project {ProjectId} exported in {ElapsedMs} ms", projectId, elapsed);

// BAD: string interpolation; one unique string per call, no fields, allocates even if disabled
_logger.LogInformation($"Project {projectId} exported in {elapsed} ms");
```

Шаблон — это константа. Хранилища логов группируют записи по нему. Плейсхолдеры становятся свойствами, по которым можно искать в Kibana. Анализатор CA2254 предупреждает о неконстантных шаблонах.

**Scope-ы** добавляют свойства в каждую строку лога внутри себя:

```csharp
using (_logger.BeginScope(new Dictionary<string, object> { ["WorkspaceId"] = workspaceId }))
{
    _logger.LogInformation("Starting import");
    await _importer.RunAsync(ct);   // logs inside also carry WorkspaceId (if the provider supports scopes)
}
```

**Source-генератор LoggerMessage** для горячих путей:

```csharp
internal static partial class ExportLog
{
    [LoggerMessage(EventId = 1001, Level = LogLevel.Information,
        Message = "Project {ProjectId} exported in {ElapsedMs} ms")]
    public static partial void ProjectExported(this ILogger logger, Guid projectId, double elapsedMs);
}

_logger.ProjectExported(projectId, elapsed.TotalMilliseconds);
```

Он генерирует код, который сначала проверяет `IsEnabled`, не делает boxing значимых (value) типов и не аллоцирует массив аргументов. Используй его для логов на горячих путях.

### Правило ревью S11: никакого PII и тел запросов/ответов в логах

Логируй статус-коды, длительности, идентификаторы. Не пиши в логи тела ответов, текст документов, email-ы, токены или сегменты перевода на уровне Information и выше. Контент Smartcat — это контент клиентов; логи хранятся дольше и их читает больше людей, чем базу данных.

```csharp
// BAD
_logger.LogWarning("Sidecar failed: {Body}", await response.Content.ReadAsStringAsync(ct));

// GOOD
_logger.LogWarning("Sidecar failed with {StatusCode} for request {RequestId}",
    (int)response.StatusCode, requestId);
```

### Частая ошибка

Использовать `LogError(ex.Message)` и терять stack trace. Передавай исключение первым аргументом: `_logger.LogError(ex, "Export of {ProjectId} failed", projectId)`.

### Совет

«В Smartcat» сервисы используют NLog (`NLog.config` в `src/Service`, `NLogCustomItemsInitializer` в `Program.cs`). Твой код всё так же пишет в `ILogger<T>`; NLog — это провайдер под капотом (скорее всего, через интеграцию платформы).

---
## 10. HttpClient и IHttpClientFactory

### Концепция

Два классических бага:

1. **Исчерпание сокетов**: `new HttpClient()` на каждый вызов, затем `Dispose()`. Каждое удаление закрывает соединение, которое зависает в `TIME_WAIT`. Под нагрузкой у машины заканчиваются эфемерные порты.
2. **Устаревший DNS**: один статический `HttpClient` навсегда. Соединения переиспользуются вечно, поэтому сервис, переехавший на новый IP, становится недоступен.

`IHttpClientFactory` решает обе проблемы. Он пулит инстансы `HttpMessageHandler` и ротирует их (по умолчанию время жизни обработчика — 2 минуты). Объекты `HttpClient` — это дешевые обертки; тяжелой частью являются именно обработчики.

```csharp
// Named client
builder.Services.AddHttpClient("pdf-sidecar", c =>
{
    c.BaseAddress = new Uri(builder.Configuration["pdfSidecar:url"]!);
    c.Timeout = TimeSpan.FromSeconds(30);
});

// Typed client
builder.Services.AddHttpClient<IRatesClient, RatesClient>(c => c.Timeout = TimeSpan.FromSeconds(10))
    .AddStandardResilienceHandler();   // Microsoft.Extensions.Http.Resilience (Polly v8)

public sealed class RatesClient(HttpClient http) : IRatesClient
{
    public Task<RatesDto?> GetAsync(string currency, CancellationToken ct) =>
        http.GetFromJsonAsync<RatesDto>($"rates/{Uri.EscapeDataString(currency)}", ct);
}
```

Альтернатива без фабрики для singleton'ов: один `HttpClient` с `new SocketsHttpHandler { PooledConnectionLifetime = TimeSpan.FromMinutes(2) }`. Это тоже решает проблему с DNS.

### Resilience и таймауты

`AddStandardResilienceHandler()` добавляет по порядку: rate limiter, общий timeout, retry с экспоненциальным backoff и jitter, circuit breaker и timeout на каждую попытку. Важные моменты:

- **Делай retry только для идемпотентных вызовов** или вызовов с ключом идемпотентности. Повторный `POST /payments` может списать деньги дважды.
- **Два timeout'а**: на попытку и общий. `HttpClient.Timeout` (по умолчанию 100 с) оборачивает всё, включая все retry, поэтому ставь его больше, чем общий timeout в resilience, либо вообще оставь управление пайплайну resilience.
- **Передавай `CancellationToken`** из реквеста, чтобы отключившийся клиент также прерывал и исходящий вызов.
- Circuit breaker'ы должны считать инфраструктурные сбои (5xx, timeout'ы), а не ошибки пользователя (4xx). Правило ревью A30 подсветит breaker, который считает любое исключение.

### Частая ошибка

Типизированный клиент, захваченный в singleton (captive dependency). Инжектируй `IHttpClientFactory` в singleton и создавай клиента на каждый вызов, либо сделай потребителя transient или scoped.

### Совет

В Smartcat вызовы к **другим сервисам Smartcat** вообще не используют сырой `HttpClient`. Ты подключаешь опубликованный NuGet-пакет `*.ApiClient` нужного сервиса и регистрируешь его через `HttpClientSettingsBuilder` (смотри «В Smartcat»). Сырые именованные клиенты `IHttpClientFactory` нужны для сторонних API или sidecar endpoint'ов, например для PDF sidecar proxy в `smartcat-ai-agents/src/Module/Agents/PdfTranslation/SidecarHttpProxy.cs`.

---

## 11. Аутентификация и авторизация

### Концепция

- **Аутентификация** отвечает на вопрос «кто ты?». Она собирает `HttpContext.User` из токена, cookie или заголовка. Ошибка дает **401**.
- **Авторизация** отвечает на вопрос «можно ли тебе это сделать?». Она проверяет policy для `User` и ресурса. Ошибка для аутентифицированного пользователя дает **403**.

Настройка JWT bearer:

```csharp
builder.Services
    .AddAuthentication(JwtBearerDefaults.AuthenticationScheme)
    .AddJwtBearer(options =>
    {
        options.Authority = builder.Configuration["auth:authority"];
        options.Audience = "projects-api";
        options.MapInboundClaims = false;   // keep "sub", do not rename to long URIs
        options.TokenValidationParameters.ClockSkew = TimeSpan.FromSeconds(30);
        options.EventsType = typeof(PlatformJwtBearerEvents);   // S21: named class, not inline lambdas
    });

builder.Services.AddScoped<PlatformJwtBearerEvents>();

builder.Services.AddAuthorizationBuilder()
    .SetFallbackPolicy(new AuthorizationPolicyBuilder().RequireAuthenticatedUser().Build())
    .AddPolicy("WorkspaceAdmin", p => p.RequireClaim("role", "workspace-admin"));
```

```csharp
public sealed class PlatformJwtBearerEvents : JwtBearerEvents
{
    public override Task MessageReceived(MessageReceivedContext context)
    {
        // Example: token from a custom header used by an internal gateway
        if (context.Request.Headers.TryGetValue("X-Token", out var token))
            context.Token = token;
        return Task.CompletedTask;
    }
}
```

- **Fallback policy** применяется к endpoint'ам, у которых вообще нет метаданных авторизации. Это превращает подход «безопасно по атрибуту» в «безопасно по умолчанию». `[AllowAnonymous]` позволяет отказаться от этого.
- **Resource-based авторизация** (`IAuthorizationService.AuthorizeAsync(User, resource, policy)`) нужна для проверок, требующих загруженной сущности, например: «этот проект принадлежит workspace вызывающего».

### Правила ревью S20 и S21

- **S20 (BLOCKER)**: каждому `[HttpPost]`, `[HttpPut]`, `[HttpPatch]`, `[HttpDelete]` нужен `[Authorize]` на action'е или контроллере (либо fallback policy). Идентичность актора берется из `User`, и никогда — из DTO.
- **S21 (MAJOR)**: JWT-обработчики событий длиннее пары строк не должны находиться inline в `Program.cs`/`Server.cs`. Вынеси их в именованный класс с методами, на которые можно написать unit-тесты.

### Частая ошибка

Путаница между 401 и 403. Отсутствующий или невалидный токен — это 401 с заголовком `WWW-Authenticate`. Валидный токен без нужных прав — это 403. Возврат 403 для отсутствующего токена ломает логику retry на клиенте.

### Совет

Внутренние service-to-service endpoint'ы часто полагаются на сетевые границы и Basic auth. Это нормальное архитектурное решение, но на ревью всё равно стоит спросить: «что мешает вызывающему внутри кластера вызвать этот endpoint на запись?»

---
## 12. Hosted services и BackgroundService

### Концепция

В `IHostedService` есть методы `StartAsync` и `StopAsync`. `BackgroundService` — это базовый класс, который крутит твой цикл `ExecuteAsync` и привязывает `stoppingToken` к завершению работы.

Последовательность завершения работы (упрощенно): SIGTERM → срабатывает `IHostApplicationLifetime.ApplicationStopping` → Kestrel перестает принимать новые соединения и дорабатывает текущие запросы (drains in-flight requests) → у hosted services вызывается `StopAsync` (в обратном порядке регистрации) → отменяется `stoppingToken` → хост ждет до `HostOptions.ShutdownTimeout` (по умолчанию 30 секунд начиная с .NET 6) → процесс завершается.

```csharp
public sealed class DeadlineNotifier : BackgroundService
{
    private readonly IServiceScopeFactory _scopes;
    private readonly ILogger<DeadlineNotifier> _logger;

    public DeadlineNotifier(IServiceScopeFactory scopes, ILogger<DeadlineNotifier> logger)
    {
        _scopes = scopes;
        _logger = logger;
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                await using var scope = _scopes.CreateAsyncScope();
                await scope.ServiceProvider.GetRequiredService<IDeadlineService>()
                    .NotifyDueAsync(stoppingToken);
            }
            catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
            {
                break;   // нормальное завершение работы
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Deadline notification cycle failed");
            }

            await Task.Delay(TimeSpan.FromSeconds(30), stoppingToken);
        }
    }
}
```

Факты, которые проверяют на собеседованиях:

- `ExecuteAsync` не должен блокироваться синхронно до своего первого `await`. При запуске хост ждет завершения `StartAsync`, а `BackgroundService.StartAsync` выполняет `ExecuteAsync` вплоть до первого настоящего `await`.
- Начиная с .NET 6, необработанное исключение в `ExecuteAsync` **останавливает хост** по умолчанию (`BackgroundServiceExceptionBehavior.StopHost`). До этого сервис падал молча.
- Передавай `stoppingToken` в каждый вызов, чтобы завершение работы происходило быстро.
- Kubernetes отправляет SIGKILL по истечении `terminationGracePeriodSeconds`. Если это время меньше, чем требуется на завершение работы, твои процессы будут оборваны.

### Частая ошибка

Использовать `BackgroundService` для бизнес-задач, которые должны переживать рестарт. У in-memory цикла нет состояния для retry, нет распределения между подами и нет идемпотентности. **В Smartcat** надежные (durable) задачи используют фреймворк для процессинга задач (см. главу 08 (Background task processing)).

### Совет

Правило ревью A2: несколько hosted services с побочными эффектами в `StartAsync`, корректность которых зависит от их порядка — это проблема (finding). Сделай порядок явным или используй один составной инициализатор.

---

## 13. Health checks

```csharp
builder.Services.AddHealthChecks()
    .AddCheck("self", () => HealthCheckResult.Healthy(), tags: ["live"])
    .AddMongoDb(/* ... */, tags: ["ready"]);

app.MapHealthChecks("/health/live", new HealthCheckOptions { Predicate = c => c.Tags.Contains("live") });
app.MapHealthChecks("/health/ready", new HealthCheckOptions { Predicate = c => c.Tags.Contains("ready") });
```

- **Liveness**: "жив ли процесс?". Если проверка падает, Kubernetes рестартует под. Делай её легкой (cheap) и без зависимостей. Если liveness проверяет базу данных, то при падении базы рестартанут все поды, что только усугубит аварию.
- **Readiness**: "может ли этот под сейчас принимать трафик?". При падении проверки под убирается из балансировщика нагрузки без рестарта. Зависимости нужно проверять здесь.
- Health-эндпоинты должны быть исключены из аутентификации и из шумного логирования запросов.

**В Smartcat** сервис smartcat-ai-agents регистрирует проверки Mongo и Redis через платформенный `ConfigureHealthChecks(...)` в `src/Service/Server.cs`.

---

## 14. Лимиты на размер запроса и стриминг тела (правила ревью S7, S22)

### Концепция

Лимиты по умолчанию:

| Лимит | По умолчанию | Где настраивается |
|---|---|---|
| `MaxRequestBodySize` в Kestrel | 30,000,000 байт (около 28.6 MB) | `KestrelServerOptions.Limits` |
| Multipart-тело (`FormOptions.MultipartBodyLengthLimit`) | 128 MB | Биндинг загрузки форм/файлов |
| In-memory порог `EnableBuffering` | 30 KB, дальше во временный файл | `HttpRequest.EnableBuffering(bufferThreshold, bufferLimit)` |

Для конкретного эндпоинта: `[RequestSizeLimit(10_000_000)]`, `[DisableRequestSizeLimit]`, или `IHttpMaxRequestBodySizeFeature` в middleware (до того, как тело будет прочитано).

**S7**: middleware, которое вызывает `Request.EnableBuffering()` и читает тело запроса в память, должно сначала проверять `ContentLength` и отклонять большие тела с кодом 413.

**S22**: раздача файлов и проксирование должны использовать стриминг. Не копируй произвольные загрузки в `MemoryStream`.

```csharp
// BAD (S22): вся загрузка в памяти; 10 параллельных загрузок по 500 MB = OOM
var buffer = new MemoryStream();
await Request.Body.CopyToAsync(buffer, ct);
await _storage.SaveAsync(buffer.ToArray(), ct);

// GOOD: прокидываем стрим насквозь с лимитом на конкретный роут
[HttpPost("files")]
[RequestSizeLimit(200_000_000)]
public async Task<IActionResult> Upload(CancellationToken ct)
{
    await _storage.SaveAsync(Request.Body, ct);   // storage читает стрим чанками
    return NoContent();
}

// GOOD: ранний отказ в middleware
if (context.Request.ContentLength is > MaxAguiBodyBytes)
{
    context.Response.StatusCode = StatusCodes.Status413PayloadTooLarge;
    return;
}
```

Для проксирования использование `HttpCompletionOption.ResponseHeadersRead` вместе с `CopyToAsync(Response.Body)` стримит upstream-ответ без его буферизации.

### Частая ошибка

Использовать `[DisableRequestSizeLimit]` "потому что загрузки падали". Это убирает единственное ограничение. Устанавливай реальный лимит под реальный максимальный размер файла.

### Совет

Реальный пример для обсуждения: `smartcat-ai-agents/src/WebModule/Middleware/AguiRequestBodyMiddleware.cs` вызывает `EnableBuffering()` и `ReadToEndAsync()`, чтобы починить JSON-тело. Дефолтный лимит Kestrel в 30 MB всё ещё его ограничивает (если при deploy его не повысили), и тело — это запрос в чат, а не файл. Ревьюер, применяющий правило S7, всё равно попросит добавить явную проверку `ContentLength` на меньший размер для этого роута.

---

## 15. Output caching и response caching

| | Response caching (`UseResponseCaching`) | Output caching (`UseOutputCache`, .NET 7+) |
|---|---|---|
| Управляется через | HTTP-заголовки `Cache-Control`, клиент может обойти | Server-side политики |
| Инвалидация | Нет (ждем истечения срока) | Теги: `EvictByTagAsync("projects")` |
| Хранилище | In memory | In memory, или Redis (.NET 8+) |
| Защита от лавины запросов (stampede) | Нет | Есть, объединение запросов (request coalescing / блокировка ресурса) |

```csharp
builder.Services.AddOutputCache(o =>
    o.AddPolicy("rates", p => p.Expire(TimeSpan.FromMinutes(5)).Tag("rates")));

app.UseOutputCache();   // после UseRouting/UseCors; до эндпоинтов

app.MapGet("/rates", GetRates).CacheOutput("rates");
```

По умолчанию output caching кеширует только `GET`/`HEAD` со статусом 200, и не кеширует аутентифицированные запросы или ответы, которые устанавливают куки. Это дефолтное поведение защищает тебя от отдачи данных одного пользователя другому.

### Частая ошибка

Кешировать ответ, который зависит от тенанта, без варьирования по тенанту (`p.SetVaryByHeader(...)` или кастомный ключ). Это утечка данных между workspace.

### Совет

Memory-хранилища живут в рамках одного пода. С N подами у тебя будет N кешей и N разных моментов вытеснения данных (eviction). Правило ревью A18 говорит то же самое про `IMemoryCache` в флоу, которые выполняются на разных подах.

---
## 16. Rate limiting middleware (.NET 7+)

```csharp
builder.Services.AddRateLimiter(o =>
{
    o.RejectionStatusCode = StatusCodes.Status429TooManyRequests;   // default is 503
    o.AddPolicy("per-workspace", context =>
        RateLimitPartition.GetTokenBucketLimiter(
            partitionKey: context.User.FindFirst("workspace_id")?.Value ?? "anonymous",
            factory: _ => new TokenBucketRateLimiterOptions
            {
                TokenLimit = 100,
                TokensPerPeriod = 50,
                ReplenishmentPeriod = TimeSpan.FromSeconds(10),
                QueueLimit = 0,
            }));
});

app.UseRateLimiter();   // after UseAuthentication if the partition uses User
app.MapPost("/exports", StartExport).RequireRateLimiting("per-workspace");
```

| Алгоритм | Поведение |
|---|---|
| Fixed window | N запросов на окно; возможны всплески на границах окна |
| Sliding window | Окно разбито на сегменты; работает более плавно |
| Token bucket | Равномерное пополнение с разрешенными всплесками |
| Concurrency | Ограничивает параллельные in-flight запросы, а не частоту |

Два момента для хорошего ответа: код отказа по умолчанию — 503, поэтому задавай 429; а limiter работает на уровне процесса, поэтому с 4 pod'ами реальный лимит будет в 4 раза больше. Для лимитов на весь кластер нужно общее хранилище или лимиты на gateway.

---

## 17. Problem details и глобальная обработка исключений

### Концепция

В .NET 8 добавили `IExceptionHandler`. Он подключается в `UseExceptionHandler()` и позволяет мапить типы исключений на ответы в DI-совместимых классах:

```csharp
internal sealed class DomainExceptionHandler : IExceptionHandler
{
    private readonly IProblemDetailsService _problemDetails;
    private readonly ILogger<DomainExceptionHandler> _logger;

    public DomainExceptionHandler(IProblemDetailsService problemDetails, ILogger<DomainExceptionHandler> logger)
    {
        _problemDetails = problemDetails;
        _logger = logger;
    }

    public async ValueTask<bool> TryHandleAsync(HttpContext context, Exception exception, CancellationToken ct)
    {
        var status = exception switch
        {
            ResourceNotFoundException => StatusCodes.Status404NotFound,
            ForbiddenException => StatusCodes.Status403Forbidden,
            DomainValidationException => StatusCodes.Status400BadRequest,
            _ => 0,
        };
        if (status == 0)
            return false;   // let the next handler (or the default 500) handle it

        _logger.LogInformation(exception, "Handled domain exception with {StatusCode}", status);
        context.Response.StatusCode = status;
        return await _problemDetails.TryWriteAsync(new ProblemDetailsContext
        {
            HttpContext = context,
            Exception = exception,
            ProblemDetails = { Status = status, Title = exception.Message },
        });
    }
}

builder.Services.AddProblemDetails(o =>
    o.CustomizeProblemDetails = c => c.ProblemDetails.Extensions["traceId"] = Activity.Current?.TraceId.ToString());
builder.Services.AddExceptionHandler<DomainExceptionHandler>();   // handlers run in registration order

app.UseExceptionHandler();
app.UseStatusCodePages();   // problem details for empty 404/405 responses too
```

### Зачем это нужно

Единая точка для маппинга исключений дает одинаковый формат ответа для всех клиентов и одно место для логирования. Problem details (RFC 9457) — это стандартный формат, который могут парсить сгенерированные клиенты и frontend'ы.

### Частая ошибка

Возвращать `exception.ToString()` или stack trace клиенту в Production. Это раскрывает внутренние пути, версии библиотек, а иногда и данные. Возвращай trace id, а детали пиши в лог.

### Совет

Не используй исключения для ожидаемых результатов на горячих путях (например, «не найдено» в цикле). Исключения стоят дорого. Мапь их на границе системы для действительно исключительных или кросс-уровневых случаев.

**В Smartcat** сервисы, написанные до .NET 8, используют для этого кастомный middleware (`UnexpectedExceptionHandlingMiddleware` в `project-tasks-service` и `smartcat-ai-agents`). Он мапит `ResourceNotFoundException` в 404, `ForbiddenException` в 403, `ArgumentException` в 400, а также добавляет correlation id и trace id. Идея та же, просто более старый API.

---

## 18. Версионирование API и OpenAPI

### Основы версионирования API

Используй пакеты `Asp.Versioning.Mvc` (для контроллеров) или `Asp.Versioning.Http` (для minimal API).

```csharp
builder.Services.AddApiVersioning(o =>
{
    o.DefaultApiVersion = new ApiVersion(1, 0);
    o.AssumeDefaultVersionWhenUnspecified = true;
    o.ReportApiVersions = true;   // api-supported-versions response header
    o.ApiVersionReader = new UrlSegmentApiVersionReader();
});

[ApiVersion("1.0")]
[ApiVersion("2.0")]
[Route("api/v{version:apiVersion}/projects")]
public sealed class ProjectsController : ControllerBase { ... }
```

| Стратегия | Пример | Примечание |
|---|---|---|
| URL segment | `/api/v2/projects` | Наглядно, дружит с кешем, самый частый вариант |
| Query string | `?api-version=2.0` | Легко добавить позже |
| Header | `api-version: 2.0` | Чистые URL, сложнее тестировать руками |

Главный навык здесь — не знание пакета, а **совместимость**: добавление опциональных полей безопасно; переименование, удаление или изменение смысла поля — это breaking change. Внутренние сервисы со сгенерированными клиентами всё равно сломают консьюмеров, если те не обновили свой NuGet-пакет.

### OpenAPI

- .NET 9+: `builder.Services.AddOpenApi()` + `app.MapOpenApi()` (`Microsoft.AspNetCore.OpenApi`). Шаблоны больше не включают Swashbuckle.
- NSwag и Swashbuckle всё ещё часто встречаются. **В Smartcat** сервисы используют NSwag: спецификация скармливается в `nswag.json`, который генерирует пакет `*.ApiClient` (`generateDtoTypes: false`, потому что DTO приходят из `Api.Contracts`). Смотри `backend-smartcat-api-contracts-client`.
- XML doc-комментарии над типами контрактов становятся описаниями в схеме. **В Smartcat** они обязательны для каждого типа и публичного свойства в `Api.Contracts`.

---

## 19. Тестирование с WebApplicationFactory

`WebApplicationFactory<TEntryPoint>` (пакет `Microsoft.AspNetCore.Mvc.Testing`) запускает реальное приложение в памяти с помощью `TestServer`. Ты тестируешь весь pipeline целиком: routing, model binding, фильтры, middleware, сериализацию, auth.

```csharp
// Program.cs uses top-level statements; make the type visible to the test project
public partial class Program;

public sealed class ProjectsApiTests
{
    private WebApplicationFactory<Program> _factory = null!;

    [SetUp]
    public void SetUp()
    {
        _factory = new WebApplicationFactory<Program>().WithWebHostBuilder(builder =>
        {
            builder.UseEnvironment("Testing");
            builder.ConfigureTestServices(services =>
            {
                services.RemoveAll<IProjectRepository>();
                services.AddSingleton<IProjectRepository, InMemoryProjectRepository>();
                services.AddAuthentication(TestAuthHandler.Scheme)
                    .AddScheme<AuthenticationSchemeOptions, TestAuthHandler>(TestAuthHandler.Scheme, _ => { });
            });
        });
    }

    [TearDown]
    public void TearDown() => _factory.Dispose();

    [Test]
    public async Task Should_return_400_when_name_is_empty()
    {
        // Arrange
        var client = _factory.CreateClient();

        // Act
        var response = await client.PostAsJsonAsync("/api/projects", new { name = "" });

        // Assert
        Assert.That(response.StatusCode, Is.EqualTo(HttpStatusCode.BadRequest));
    }
}
```

- `ConfigureTestServices` выполняется после собственных регистраций приложения, поэтому твои замены побеждают.
- Тестовый auth handler лучше, чем отключение auth: ты по-прежнему тестируешь `[Authorize]` и политики.
- Держи одну фабрику на fixture, если приложение долго стартует, и сбрасывай состояние между тестами.

**В Smartcat** кастомный хост (`StandardHostBuilder`, модули, роли) усложняет прямое использование обычного `WebApplicationFactory<Program>`, поэтому основной стиль тестирования — это unit-тесты с NUnit и FakeItEasy (смотри главу 10 (Unit and integration testing)). Прежде чем писать новую обвязку для интеграционных тестов, проверь тестовые проекты в репозитории на наличие уже готовой.
## 20. Советы по производительности

| Совет | Почему |
|---|---|
| Асинхронность везде; никогда не используй `.Result` / `.Wait()` на путях запроса | Блокирует thread пула; под нагрузкой вызывает истощение пула thread-ов и timeout-ы (глава 03 (Async и await в деталях)) |
| Никакого синхронного I/O | Kestrel задает `AllowSynchronousIO = false`; синхронное чтение `Request.Body` выбросит исключение. Не включай это, чтобы "починить" ошибку |
| Стриминг больших тел запроса | Помогает избежать аллокаций в LOH и OOM (раздел 14) |
| Пулинг буферов и объектов | `ArrayPool<byte>.Shared`, `ObjectPool<T>`, `RecyclableMemoryStream` снижают нагрузку на GC |
| Используй `IHttpClientFactory` | Переиспользование соединений, никакого исчерпания сокетов |
| Используй `CancellationToken` из запроса (`HttpContext.RequestAborted`) | Останавливает работу для ушедших клиентов |
| Source generator `LoggerMessage` на горячих путях | Никакого боксинга, ноль аллокаций в выключенном состоянии |
| Пагинация списочных эндпоинтов | Неограниченные списки — это проблема с latency и памятью (правило ревью A21) |
| Избегай вызовов N+1 в цикле | Батчевое чтение (правило ревью A20) |
| Сжатие ответов только там, где прокси уже этого не делает | Затраты CPU; а также риск BREACH-атаки с секретами в сжатых HTTPS-ответах |
| Сначала измерь | `dotnet-counters` (длина очереди пула thread-ов, GC), `dotnet-trace`, трейсы в Jaeger |

---

## В Smartcat

Сервисы Smartcat запускают ASP.NET Core под кастомным in-house фреймворком хостинга: **Smartcat.AppPlatform / ModuleHosting**. Ты по-прежнему пишешь контроллеры, middleware и регистрации `IServiceCollection`. Фреймворк берет на себя настройку хоста, загрузку конфигов, логирование запросов, observability и клиенты сервисов. Примеры ниже взяты из `project-tasks-service` (PTS), `smartcat-ai-agents` и монолита `smartcat`.

### Program.cs: глаголы, а не просто "run"

`project-tasks-service/src/Service/Program.cs` парсит глаголы командной строки. Один и тот же бинарник может запускать сервер или миграции базы данных:

```csharp
return await parserResult.MapResult(
    (RunOptions options) =>
        StandardWebApplicationBuilderConfigurator.Create().RunServer(logger, options),
    (MigrateOptions options) =>
        StandardWebApplicationBuilderConfigurator.Create().RunMigrator(logger, options.MigratorArgs?.ToArray()),
    _ => { Console.WriteLine(HelpText.AutoBuild(parserResult)); return Task.FromResult(1); });
```

### Server.cs: цепочка StandardHostBuilder

`src/Service/Server.cs` — это эквивалент `WebApplication.CreateBuilder` + настройка pipeline. Упрощенно из PTS:

```csharp
var host = webApplicationBuilderConfigurator
    .UseCommonConfigs()                     // слои .configurations (ниже)
    .ConfigureModules(logger, options)      // Modules.cs, для каждой роли приложения
    .BuildHost(logger, options)             // StandardHostBuilder: логгер, проброшенные заголовки, логирование запросов...
    .ConfigureApiClients()                  // сгенерированные клиенты для других сервисов Smartcat
    .Build();

await host.RunAsync();
```

Внутри `BuildHost`:

```csharp
return StandardHostBuilder.Create(webApplicationBuilderConfigurator)
    .UseLogger(logger)
    .UseForwardedHeaders()
    .ConfigureGlobalRequestLogger<RequestLoggerAttribute>()
    .ConfigureServices((services, _) => services.AddSwaggerGen())
    .ConfigureApplication(app =>
    {
        if (appRoles.Contains(AppRole.Web))
        {
            app.UseMiddleware<UnexpectedExceptionHandlingMiddleware>();
            app.UseSwagger();
            app.UseSwaggerUI();
        }
    })
    .ConfigureObservability(["project_tasks_service", MongoDBPersistenceTelemetry.ActivitySourceName]);
```

`ConfigureServices` — это место, где ты бы вызвал `builder.Services.Add...`. `ConfigureApplication` — место для `app.Use...`. Роутинг, маппинг эндпоинтов и логирование запросов, скорее всего, добавляются платформой вокруг твоих middleware, так что изучи порядок платформы, прежде чем делать предположения о своем.

### Роли приложения: один бинарник, несколько deploy-ев

У сервиса есть роли, такие как `Web` (HTTP API) и `Processing` (Kafka-консюмеры, outbox, обработчики задач). В монолите также есть `SignalR`, `Admin` и `ClientPortal`. Если роль не передана, PTS запускает все роли. В Kubernetes Helm `instanceGroups` делают deploy одного и того же образа несколько раз с разными ролями (например, `web` с `roles: [Web]` и `processing` с `roles: [Processing]`), поэтому HTTP-latency и фоновая нагрузка масштабируются независимо.

Проверки Role появляются в трех местах: выбор модулей (`Modules.cs`), регистрация сервисов (`ConfigureServices`) и настройка pipeline (`ConfigureApplication`). Middleware, зарегистрированная только под `AppRole.Web`, не существует в pod-ах processing. Держи это в голове, когда баг «происходит только в processing».

### Modules.cs: корень композиции

`project-tasks-service/src/Service/Modules.cs`:

```csharp
builder = configureCommonModules(builder);          // persistence, Kafka, настройки, observability

if (appRoles.Contains(AppRole.Web))
    builder = builder.Module<WebModule.Module>();   // контроллеры

if (appRoles.Contains(AppRole.Processing))
    builder = builder
        .Module<Kafka.Consumer.Module>()
        .Module<DomainEvents.OutboxProcessing.TaskModule>()
        .Module<ConsumerModule.Module>()
        .Module<TaskProcessing.TaskProcessingRunnerModule>();
```

`smartcat/WebApplication/WebService/Modules.cs` монолита следует тому же паттерну, но в большем масштабе: общие модули, затем `configureWebModules`, `configureProcessingModules`, `configureSignalRModules`, `configureAdminAppModules` для каждой роли. Каждая фича в `smartcat/Features/` предоставляет проекты `*.Module`, `*.WebModule`, `*.TaskModule` и `*.ConsumerModule`, а монолит выбирает, какие из них загружать.

### Модуль регистрирует контроллеры и сервисы

Модуль — это класс, который наследуется от `ServiceProviderModule` и переопределяет `Load`. `project-tasks-service/src/WebModule/Module.cs` (в сокращении):

```csharp
public class Module : ServiceProviderModule
{
    public override void Load(IServiceCollection services, IConfiguration configuration)
    {
        AddController<ProjectTasksController>();
        AddController<ScopesController>();
        AddController<AssignmentTemplatesController>();

        services.AddSingleton<IAssignmentTemplateRequestValidator, AssignmentTemplateRequestValidator>();
        services.AddSingleton<Profile, AssignmentTemplatesProfile>();   // профиль AutoMapper
    }
}
```

Контроллеры регистрируются **явно** с помощью `AddController<T>()`. Скорее всего, это означает, что класс контроллера, который не добавлен в загруженный модуль, не будет доступен, даже если он существует в сборке. Когда «мой новый эндпоинт отдает 404», в первую очередь проверяй это.

Настройки регистрируются в модуле настроек с помощью `AddConfigOptions<T>()`:

```csharp
public class SettingsModule : ServiceProviderModule
{
    public override void Load(IServiceCollection services, IConfiguration configuration)
    {
        services.AddConfigOptions<SmartcatUrlsSettings>();
        services.AddConfigOptions<ScopeRepositorySettings>();
    }
}

public class ScopeRepositorySettings : IConfig
{
    public static string SectionName => "scopeRepositorySettings";

    /// <summary>Верхняя граница времени агрегации; операторы могут уменьшить её без redeploy.</summary>
    public TimeSpan ShortDocumentInfoMaxTime { get; init; } = TimeSpan.FromSeconds(30);
}
```

Класс настроек сам называет свою секцию через `IConfig.SectionName`, а `AddConfigOptions<T>`, вероятно, биндит эту секцию к паттерну options, так что консюмеры инжектят `IOptions<T>` или монитор. Обрати внимание на дефолт в коде: сервис продолжит работать, даже если секция отсутствует.
### Слои конфигурации: .configurations вместо appsettings.json

`Server.cs` загружает конфиг вот так:

```csharp
var variables = new DefaultTemplateVariables();
var basePath = ConfigurationDirectoryFinder.Get(AppContext.BaseDirectory, ".configurations");

configurationBuilder
    .AddDefaultTemplatedJsonFiles(basePath, variables, customConfigNames: ["config"])
    .AddTemplatedJsonFilesFromEnvironmentVariable(variables);
```

Порядок загрузки (последний побеждает), управляется через `ENV_GROUP`, `ENV_NAME` и `ENV_NAMESPACE`:

```mermaid
flowchart TB
    A[".configurations/common.json<br/>full schema, safe defaults"] --> B["{ENV_GROUP}/common.json<br/>development / staging / production / testing"]
    B --> C["{ENV_GROUP}/{ENV_NAME}/common.json + config.json<br/>e.g. production/europe"]
    C --> D["{ENV_GROUP}/{ENV_NAME}/{ENV_NAMESPACE}/...<br/>e.g. one staging feature environment"]
    D --> E["files from SMARTCAT_CONFIG_PATHS (if set)"]
    E --> F["development/override.dev.json<br/>personal, git-ignored, Development only"]
    F --> G["Kubernetes secrets, merged last in deployed environments"]
```

Правила из `backend-smartcat-microservice-config`:

- `common.json` — это **схема**: каждый ключ, который использует сервис, с независимыми от окружения дефолтами. Файлы окружений переопределяют только то, что отличается.
- Никаких реальных кредов в `common.json`. Продакшен-секреты подтягиваются из хранилища секретов, а не из git.
- Значения поддерживают шаблоны: `"database": "${ENV_NAMESPACE}_my-service"` изолирует базу данных, топики Kafka и префикс бакета S3 для каждого стейджинг-стенда.
- `override.dev.template.json` закоммичен в репозиторий. Ты копируешь его в `override.dev.json` (добавлен в gitignore) и вписываешь туда имя своей локальной базы и неймспейс Kafka.
- Новый ключ, используемый на продакшене, должен быть задан в каждом продакшен-регионе (`europe`, `america`, `asia`) или в `production/common.json`.

Связка с собеседованием: это та же самая идея слоев, что и в `appsettings.{Environment}.json`, просто с большим числом уровней и шаблонными переменными. Массивы по-прежнему сливаются по индексу.

### Вызовы других сервисов Smartcat

Никаких голых `HttpClient` для сервисов Smartcat. Правило из `backend-smartcat-service-communication`:

```csharp
public static IStandardHostBuilder ConfigureApiClients(this IStandardHostBuilder standardHostBuilder)
{
    var builder = HttpClientSettingsBuilder.Create()
        .ConfigureScolApiClient()
        .ConfigureFeatureFlagServiceClient()
        .ConfigureSkillInventoryServiceApiClients();

    return standardHostBuilder.ConfigureApiClients(builder);
}
```

```json
{
  "FeatureFlagServiceApi": { "url": "", "timeout": "00:00:30", "maxRetryCount": 10 }
}
```

Имя секции должно совпадать с константой внутри пакета ApiClient. URL в `common.json` остается пустым и задается для каждого окружения. Ошибки прилетают как `{Service}ApiException` с полем `StatusCode`. Правила ревью A6 и A17 это подтверждают: конфиг клиента должен лежать вместе с библиотекой клиента, а новый самописный `*Client` для внутреннего API — это замечание на ревью (finding).

### Middleware в smartcat-ai-agents

`smartcat-ai-agents/src/Service/Server.cs`, `ConfigureApplication` для роли `Web` (порядок как в коде):

```csharp
appBuilder.UseCors();
appBuilder.UseMiddleware<UnexpectedExceptionHandlingMiddleware>();
appBuilder.UseMiddleware<AuthMiddleware>();
appBuilder.UseMiddleware<AguiRequestBodyMiddleware>();
appBuilder.UseMiddleware<SseKeepaliveMiddleware>();
appBuilder.UseOpenApi();
appBuilder.UseSwaggerUi();
webApp.MapAgentEndpoints();   // keyed AIAgent services mapped with MapAGUI

mcpApp.UseWhen(
    ctx => ctx.Request.Path.StartsWithSegments("/mcp"),
    branch => branch.UseMiddleware<ForwardedJwtContextMiddleware>());
mcpApp.MapMcp("/mcp");
```

Вещи, которые стоит обсудить на собеседовании или ревью:

- **`UseWhen`** создает ветвление (branch) только для `/mcp`. Этот путь получает авторизацию из проброшенного JWT, тогда как остальные роуты используют заголовок `X-Token` через `AuthMiddleware`.
- MCP-сервер регистрируется с помощью `WithHttpTransport(o => o.Stateless = true)`. Комментарий в коде объясняет почему: если реплик больше одной, stateful-сессия, привязанная к одному поду, ломает round-robin балансировку. Это отличный пример проблемы "состояние внутри пода" (per pod state).
- CORS использует `AllowAnyOrigin()`. Это допустимо только потому, что авторизация работает через явный токен в заголовке, а не через куки (скорее всего, причина именно в этом). С cookie-авторизацией это было бы серьезной проблемой.
- Для некоторых внутренних эндпоинтов аутентификация использует кастомную схему `BasicAuthenticationHandler` и именованную политику авторизации (authorization policy).
- Health checks (проверки жизнеспособности): `ConfigureHealthChecks(...)` для хранилищ Mongo и Redis.

### Реальный код, показывающий правила ревью

| Правило | Где это можно увидеть |
|---|---|
| A16 (service locator) | `UnexpectedExceptionHandlingMiddleware` в PTS принимает `IServiceProvider` в конструкторе, чтобы достать синглтон `ISentryWeb`. Конструктор convention middleware может принимать синглтоны напрямую, так что заинжектить `ISentryWeb` было бы понятнее |
| S7 (буферизация без ограничений) | `AguiRequestBodyMiddleware` в smartcat-ai-agents (секция 14) |
| Фильтры с DI | `SingletonTypeFilterAttribute` в PTS реализует `IFilterFactory` с `IsReusable => true` и создает фильтр один раз с помощью `ActivatorUtilities` |
| Keyed services (именованные сервисы) | `GetRequiredKeyedService<AIAgent>(RuntimeAgentKeys.Smartcat)` в `AgentEndpoints.cs` |
| Опции (options) с дефолтными значениями | `ScopeRepositorySettings` в PTS |

Не воспринимай это как "плохой код". У реального кода есть история и контекст. Используй эти примеры, чтобы потренироваться задавать вопрос на ревью: "какой риск это создает и принят ли этот риск осознанно?"
## Уголок собеседований

### Ты на месте кандидата

**1. Расскажи, что происходит, когда HTTP-запрос достигает приложения на ASP.NET Core.**
Хороший ответ включает:
- Kestrel принимает соединение, парсит HTTP, создает `HttpContext`, создает DI scope.
- Запрос проходит через middleware в порядке их регистрации; routing выбирает endpoint.
- Auth middleware собирает `User` и проверяет политики endpoint.
- Endpoint выполняется (для MVC: filters, model binding, action, result); ответ возвращается
  через middleware в обратном порядке; scope уничтожается.

**2. Почему важен порядок middleware? Приведи два конкретных примера.**
Хороший ответ включает:
- Authentication перед authorization, иначе `User` будет пустым.
- Exception handler первым, чтобы он оборачивал всё остальное.
- CORS перед authorization, чтобы preflight-запросы не отклонялись.
- Routing перед всем, что читает метаданные endpoint.

**3. Convention-based middleware против `IMiddleware`?**
Хороший ответ включает:
- Convention: один инстанс, scoped-сервисы передаются только через параметры `InvokeAsync`.
- `IMiddleware`: резолвится из DI на каждый запрос, нужно регистрировать, constructor injection для scoped
  сервисов безопасен.

**4. Middleware или filter — как выбрать?**
Хороший ответ включает:
- Middleware: на каждый запрос, нет контекста MVC.
- Filters: только для MVC, видят аргументы action, model state, результаты; exception filters не ловят
  исключения при выполнении результата или ошибки в middleware.
- Endpoint filters для minimal APIs.

**5. Объясни три DI lifetime и проблему captive dependency.**
Хороший ответ включает:
- Определения и правило «никогда не завись от более короткого lifetime».
- Что происходит на самом деле (инстанс из первого запроса сохраняется навсегда), почему это проблема безопасности с
  состоянием tenant.
- `ValidateScopes`/`ValidateOnBuild` и способы починки (`IServiceScopeFactory`, параметры методов).

**6. Почему инжектить `IServiceProvider` — это код с запашком? В каких случаях это ок?**
Хороший ответ включает:
- Скрытые зависимости, поздние падения, сложнее писать тесты.
- Ок в composition root, фабриках, при старте hosted service.
- Альтернатива: `IServiceScopeFactory` с задокументированной причиной.

**7. `IOptions` против `IOptionsSnapshot` против `IOptionsMonitor`?**
Хороший ответ включает:
- Lifetimes (singleton, scoped, singleton), поведение при перезагрузке (reload).
- `IOptionsSnapshot` нельзя внедрить в singleton.
- `ValidateOnStart` и `IValidateOptions<T>` для fail-fast конфигурации.

**8. Что не так с `new HttpClient()` на каждый запрос? А с одним статическим клиентом?**
Хороший ответ включает:
- Socket exhaustion (`TIME_WAIT`) против протухшего DNS.
- Пулинг и ротация хендлеров в `IHttpClientFactory`, либо `PooledConnectionLifetime`.
- Typed clients по умолчанию transient: не захватывай их в singletons.

**9. Как сделать исходящие вызовы отказоустойчивыми (resilient)?**
Хороший ответ включает:
- Timeouts (на попытку и общие), retries с backoff и jitter, circuit breaker.
- Делай retry только для идемпотентных операций; ключи идемпотентности.
- Прокидывай `CancellationToken`; не считай 4xx как ошибки для circuit breaker.

**10. 401 против 403, и как ты защищаешь пишущие endpoints?**
Хороший ответ включает:
- 401 = не аутентифицирован, 403 = аутентифицирован, но нет прав.
- `[Authorize]` на запись, либо fallback-политика; identity из `User`, а не из тела запроса.
- Resource-based проверки для владения (ownership).

**11. Как работает graceful shutdown для `BackgroundService`?**
Хороший ответ включает:
- SIGTERM, `ApplicationStopping`, `StopAsync`, `stoppingToken`, `ShutdownTimeout`.
- Необработанные исключения останавливают хост начиная с .NET 6.
- Scope на каждую итерацию; для надежной работы нужна durable-очередь, а не in-memory цикл.

**12. Как безопасно обрабатывать загрузку больших файлов?**
Хороший ответ включает:
- Дефолтные лимиты (30 MB в Kestrel), `[RequestSizeLimit]` на роут, 413.
- Streaming вместо `MemoryStream`; `ResponseHeadersRead` для прокси.

**13. Как реализовать глобальную обработку ошибок в .NET 8?**
Хороший ответ включает:
- `IExceptionHandler` + `AddProblemDetails` + `UseExceptionHandler`.
- Маппинг доменных исключений в статус-коды; trace id; никаких stack traces клиентам.

**14. Liveness против readiness checks?**
Хороший ответ включает:
- Liveness рестартит под, readiness убирает из балансировки нагрузки.
- Никаких зависимостей в liveness.

**15. Controllers или minimal APIs для нового сервиса?**
Хороший ответ включает:
- Реальные tradeoffs (filters, структура, AOT, typed results, генерация клиентов), а не просто дань моде.
- Конвенции команды и тулинг (например, генерация клиентов через NSwag) — валидные причины.

### Ты на месте интервьюера

**О чем спрашивать.** Начни с открытого вопроса («что происходит между Kestrel и твоим controller?»)
и обращай внимание на структуру ответа. Затем перейди к DI lifetimes с примером кода, в котором есть captive
dependency, и попроси кандидата найти баг. Закончи производственным сценарием: «один
из партнерских сервисов начал тормозить; наши API pods перестали отвечать. Что будешь проверять?»

**Вопросы для проверки глубины:**
- «Твоему singleton нужен текущий пользователь. Какие у тебя есть варианты?» (scope factory, метод
  с параметром, `IHttpContextAccessor` и его ограничения в background-коде).
- «Почему `UseAuthorization` требует наличия `UseRouting` перед ним?» (endpoint metadata).
- «У rate limiter стоит лимит 100 rpm, а у нас 6 pods. Каким будет реальный лимит?»
- «Где бы ты разместил retry: в клиенте, в gateway или в обоих местах?» (retry storms, budgets).
- «Что происходит с запросами in-flight во время deploy?» (drain, `terminationGracePeriodSeconds`,
  readiness).
- «У класса options есть ключ только в `production/europe`. Что сломается в других регионах?»

**Зеленые флаги:**
- Объясняет, **почему** нужен такой порядок и lifetimes, а не просто заученные правила.
- Упоминает failure modes, которые проявляются только под нагрузкой или при наличии нескольких pods.
- Разделяет validation (форма/схема) и authorization (ownership).
- Говорит про timeouts и cancellation без наводящих вопросов.
- Знает, что фреймворк добавляет по умолчанию, и всё равно пишет явный код.

**Красные флаги:**
- «Просто делай всё singleton для производительности.»
- `new HttpClient()` внутри блока `using` как нормальный паттерн.
- Ловит все исключения в controllers и возвращает 200 с флагом ошибки.
- Читает `UserId` из тела запроса для операций записи.
- Не может сказать, для чего нужны `ValidateOnStart` или `stoppingToken`.

**Критерии оценки:**

| Уровень | Сигналы |
|---|---|
| Junior | Знает три lifetime и что существует порядок middleware; пишет работающие controllers |
| Senior | Находит captive dependencies, объясняет порядок в pipeline с причинами, использует валидацию options, `IHttpClientFactory`, resilience, `IExceptionHandler`; знает 401/403 и liveness/readiness |
| Staff | Рассуждает о multi-pod поведении (кэши, rate limits, сессии), безопасности при shutdown и deploy, конфигурации между окружениями и регионами, правилах ревью как балансе рисков; проектирует secure-by-default дефолты (fallback policy, лимиты на размер, fail-fast config) |

---
## Упражнения

1. **Исправь pipeline.** Этот API возвращает 401 на каждый вызов, а CORS preflight падает. Исправь порядок
   и объясни каждое действие.

   ```csharp
   app.UseAuthorization();
   app.MapControllers();
   app.UseCors();
   app.UseAuthentication();
   app.UseRouting();
   app.UseExceptionHandler();
   ```

2. **Найди баг.** Под нагрузкой пользователи иногда видят в письмах имя чужого workspace.

   ```csharp
   builder.Services.AddScoped<IUserContext, HttpUserContext>();
   builder.Services.AddSingleton<IEmailComposer, EmailComposer>();

   public sealed class EmailComposer(IUserContext user) : IEmailComposer
   {
       public string Compose(string body) => $"[{user.WorkspaceName}] {body}";
   }
   ```

3. **Напиши middleware.** Напиши middleware, который отклоняет запросы к `/api/import` с телом
   больше 5 МБ со статусом 413, до чтения самого тела. Укажи, что ты выбрал: подход по соглашению (convention) или
   `IMiddleware`, и почему.

4. **Опции.** Создай `PdfSidecarOptions` (`Url`, `Timeout`, `MaxRetries`), привязанный к секции
   `pdfSidecar`, с валидацией при старте (URL обязателен, timeout от 1 до 120 секунд). Зарегистрируй
   именованный `HttpClient`, который его использует. Какой интерфейс опций будет использовать singleton-потребитель, если
   дежурным нужно менять `Timeout` без redeploy?

5. **Задача в Smartcat.** Ты добавляешь новый контроллер `ReportsController` в PTS и новую секцию настроек
   `reportsSettings`. Перечисли все файлы, которые ты затронешь (код и `.configurations`), и что ты добавишь в
   каждый из них. Локально твой endpoint возвращает 404. Что ты проверишь в первую очередь?

6. **Дизайн.** `BackgroundService` публикует outbox-события каждую секунду. Опиши, как он должен
   вести себя при получении SIGTERM, при падении Mongo и при непредвиденном исключении. Что .NET делает по
   умолчанию с необработанным исключением в `ExecuteAsync`?

<details>
<summary>Заметки с ответами</summary>

1. Правильный порядок: `UseExceptionHandler` → `UseRouting` → `UseCors` → `UseAuthentication` →
   `UseAuthorization` → `MapControllers`. Обработчик исключений идет первым, чтобы оборачивать все. Routing перед CORS
   и авторизацией, чтобы они видели метаданные endpoint'а. CORS перед аутентификацией, чтобы успешно проходил preflight.
   Аутентификация перед авторизацией, чтобы был установлен `User`. Endpoint'ы в самом конце, потому что middleware, добавленный после
   терминального endpoint'а, не выполняется для совпавших маршрутов.

2. Captive dependency (A1): singleton `EmailComposer` навсегда сохраняет первый попавшийся `HttpUserContext`.
   Исправление: зарегистрируй `EmailComposer` как scoped, либо передавай имя workspace как параметр.
   Также включи `ValidateScopes`/`ValidateOnBuild` в тестах, чтобы это падало еще при запуске.

3. Пример (на основе соглашений, так как scoped-зависимости не нужны):

   ```csharp
   public sealed class ImportSizeLimitMiddleware(RequestDelegate next)
   {
       private const long MaxBytes = 5 * 1024 * 1024;

       public Task InvokeAsync(HttpContext context)
       {
           if (context.Request.Path.StartsWithSegments("/api/import"))
           {
               if (context.Request.ContentLength is > MaxBytes)
               {
                   context.Response.StatusCode = StatusCodes.Status413PayloadTooLarge;
                   return Task.CompletedTask;
               }

               var feature = context.Features.Get<IHttpMaxRequestBodySizeFeature>();
               if (feature is { IsReadOnly: false })
                   feature.MaxRequestBodySize = MaxBytes;   // also covers chunked bodies without Content-Length
           }

           return next(context);
       }
   }
   ```

   Подход по соглашениям (convention-based) отлично подходит, потому что у middleware нет scoped-зависимостей. Атрибут
   `[RequestSizeLimit(5_242_880)]` на конкретном endpoint'е — более простая альтернатива, если это нужно только для одного action.

4. `AddOptions<PdfSidecarOptions>().BindConfiguration("pdfSidecar").ValidateDataAnnotations()`
   `.ValidateOnStart()` вместе с атрибутами `[Required, Url]` и `[Range]` для значения в секундах, либо
   `IValidateOptions<T>` для `TimeSpan`. Именованный клиент: `AddHttpClient("pdf-sidecar", (sp, c) =>`
   `{ var o = sp.GetRequiredService<IOptions<PdfSidecarOptions>>().Value; c.BaseAddress = new(o.Url);`
   `c.Timeout = o.Timeout; })`. Для изменения «на горячую» в singleton'е: `IOptionsMonitor<T>.CurrentValue`, который читается
   при каждом вызове. Учти, что `Timeout` именованного клиента задается при его создании, поэтому монитор
   надо читать в момент вызова (или использовать `CancellationTokenSource` на запрос) для реального изменения «на горячую».

5. Файлы: контроллер в `src/WebModule/Controllers/`; `AddController<ReportsController>()` в
   `src/WebModule/Module.cs`; класс настроек, реализующий `IConfig` с `SectionName` и
   значениями по умолчанию; `AddConfigOptions<ReportsSettings>()` в модуле настроек; секция в
   `.configurations/common.json` (полная схема); переопределения в файлах окружений только если значения
   отличаются (во всех production-регионах, если нужно); `override.dev.json` локально, если нужно персональное
   значение. При 404 сначала проверь, что контроллер зарегистрирован в модуле, который загружается для
   роли `Web`, а затем проверь шаблон маршрута и ограничения (constraints).

6. SIGTERM: `stoppingToken` отменяется; цикл завершается на следующем await; текущая пачка
   завершается или чисто отменяется в рамках `ShutdownTimeout`; неразосланные события остаются в
   outbox для следующего pod'а. Падение Mongo: перехватить, залогировать один раз за цикл с backoff, оставить цикл
   работать; readiness может отдавать unhealthy. Непредвиденное исключение: перехватить внутри цикла и залогировать;
   начиная с .NET 6 исключение, покинувшее `ExecuteAsync`, останавливает host
   (`BackgroundServiceExceptionBehavior.StopHost`). Создавай один DI scope на каждую итерацию.

</details>

---

## Итоги

- `builder.Build()` разделяет регистрацию и настройку pipeline. Не собирай второй контейнер.
- Порядок middleware — это поведение: обработчик исключений первый, routing перед CORS/auth, аутентификация
  перед авторизацией, endpoint'ы последние.
- Middleware по соглашениям (convention) создается один раз; scoped-зависимости передаются в `InvokeAsync` или используют
  `IMiddleware`.
- Фильтры работают только в MVC и видят контекст action'а; глобальные сквозные задачи и обработка исключений должны жить в
  middleware (`IExceptionHandler` в .NET 8).
- Никогда не завись от более короткого lifetime (A1). Используй `IServiceScopeFactory` в background-сервисах, и
  держи `IServiceProvider` подальше от бизнес-кода (A16).
- Используй типизированные опции с `ValidateOnStart`; `IOptionsMonitor` для изменений на лету; никакого сырого
  `IConfiguration` в бизнес-классах (S10, S17).
- Пиши логи с шаблонами сообщений и id, никогда не логируй тела запросов или PII (S11).
- Исходящий HTTP: `IHttpClientFactory`, timeout'ы, retry только для идемпотентных вызовов. В Smartcat,
  сгенерированные пакеты `*.ApiClient` используются для межсервисных вызовов.
- `[Authorize]` на каждом пишущем endpoint'е и получение identity из `User` (S20); JWT-события в именованном классе
  (S21); ограничивай по размеру и стримь тела запросов (S7, S22).
- В Smartcat: `StandardHostBuilder` + модули + роли приложения (app roles); контроллеры регистрируются через
  `AddController<T>()`; конфиг собирается из `.configurations/common.json` → окружение → регион/namespace
  → `override.dev.json`.

Колода Anki: anki/05-aspnet-core.txt
