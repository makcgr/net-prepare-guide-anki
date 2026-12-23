<!-- src-sha256: 0ff2a6c5a87e -->
# 13. Безопасный .NET-код: OWASP на практике

**Почему эта глава важна**

Вопросы по безопасности на .NET-интервью редко звучат как «перечисли OWASP Top 10». Обычно это «вот контроллер, что с ним не так?». Интервьюер хочет проверить, заметишь ли ты отсутствие проверки прав на объект (ownership check), URL, которым управляет пользователь, или секрет в коде. В реальной работе этот навык значит еще больше: в multi-tenant SaaS-продукте один забытый фильтр может показать данные одного клиента другому. Эта глава носит защитный характер и ориентирована на ревью. Она показывает, как выглядит каждый риск в коде на C#, ASP.NET Core и MongoDB, как его исправить, как протестировать и насколько это серьезно.

**Чему ты научишься**

- Делать ревью C#-диффа и находить самые критичные баги безопасности за пару минут в четком порядке.
- Объяснять изоляцию тенантов, IDOR и проверки владения, а также писать правильные проверки.
- Распознавать NoSQL-инъекции, path traversal, SSRF и небезопасную десериализацию в .NET-коде и исправлять их.
- Выбирать правильный криптографический примитив: хеширование, хеширование паролей, деривация ключей или шифрование.
- Настраивать безопасные значения по умолчанию в ASP.NET Core: HTTPS, HSTS, CORS, antiforgery, data protection, лимиты на размер тела запроса.
- Оценивать находку (Critical / Warning / Suggestion, или BLOCKER / MAJOR / MINOR) и обосновывать оценку.

---

## 13.1 Карта: OWASP Top 10 и как эта глава его использует

OWASP (Open Worldwide Application Security Project) публикует список из десяти самых частых категорий рисков для веб-приложений. Чек-лист security-ревью Smartcat использует редакцию **2021** года и фокусируется на категориях, которые чаще всего встречаются в диффах C#-бэкенда:

| Код | Категория | Типичный пример в .NET |
|---|---|---|
| A01 | Broken Access Control | `GetById(id)` без проверки прав; пропущенный `[Authorize]` |
| A02 | Cryptographic Failures | `MD5` для паролей; захардкоженный API-ключ; `System.Random` для токенов |
| A03 | Injection | Пользовательская строка, сконкатенированная в фильтр `BsonDocument`; `Path.Combine` с пользовательским вводом |
| A05 | Security Misconfiguration | `ex.ToString()` в ответе; `AllowAnyOrigin()` |
| A07 | Identification and Authentication Failures | JWT декодируется, но не валидируется |
| A09 | Security Logging and Monitoring Failures | PII в логах; нет записи аудита об изменении прав |
| A10 | Server-Side Request Forgery (SSRF) | `HttpClient.GetAsync(request.Url)` |

Остальные три категории из списка 2021 года тоже появляются в этой главе, но внутри других разделов:

- **A04 Insecure Design** — покрывается моделированием угроз (13.2) и изоляцией тенантов (13.3).
- **A06 Vulnerable and Outdated Components** — покрывается гигиеной supply-chain (13.13).
- **A08 Software and Data Integrity Failures** — небезопасная десериализация формально относится сюда; эта глава обсуждает её рядом с инъекциями (13.6), потому что на ревью она выглядит как инъекция.

Совет: OWASP опубликовал новую редакцию в 2025 году, где порядок в списке изменён (например, SSRF переехал в Broken Access Control, а проблемы supply-chain получили свою категорию). Идеи в этой главе от этого не меняются. На интервью уточняй, какую редакцию ты имеешь в виду, если используешь коды.

### Две шкалы критичности, с которыми ты столкнешься

За этой главой стоят два навыка для ревью, и они используют две шкалы. Они довольно хорошо мапятся друг на друга:

| Чек-лист OWASP | Rule-based ревью (S1–S22) | Значение | Влияние на merge request |
|---|---|---|---|
| Critical | BLOCKER | Уязвимость можно эксплуатировать или она сливает данные; нужно исправить до мерджа | `changes_requested` |
| Warning | MAJOR | Реальная слабость, требует исправления или явного решения | `needs_review` |
| Suggestion | MINOR | Харденинг или консистентность | `needs_review` или комментарий |
| — | Нет находок | — | `approved` |

Логика критичности простая: **любой Critical → changes requested**; только Warnings/Suggestions → needs review; ничего → approved.

**В Smartcat:** в чек-листе также есть таблица исключений. Дело не в том, что «тесты не важны». Дело в реальном уровне риска для кода:

| Паттерн файла | Правило |
|---|---|
| `test-workflows/**` | Пропускать полностью — политика security-команды, никаких находок |
| `*Tests.cs`, `*Tests/**`, `*.test.ts`, `*.spec.ts` | Понижать Critical → Warning |
| `*Migration.cs` | Понижать Critical → Warning |
| `*Example*`, `*Sample*`, `*Mock*` | Понижать Warning → Suggestion |

Почему понижать, а не пропускать: захардкоженный секрет в файле с тестами — это всё ещё слитый секрет, если он настоящий. Меньше вероятности, что он настоящий, поэтому оценка ниже, но находка остается видимой.

---

## 13.2 Моделирование угроз за 10 минут: STRIDE

**Концепция.** Модель угроз отвечает на четыре вопроса: что мы строим, что может пойти не так, что мы с этим делаем, и хорошо ли мы справились. STRIDE — это чек-лист для второго вопроса. Каждая буква — это класс угроз, и каждый класс нарушает одно свойство безопасности.

| Буква | Угроза | Нарушенное свойство | Пример в .NET / SaaS | Типичный контроль |
|---|---|---|---|---|
| S | Spoofing | Аутентификация | Подделанный JWT; ID актора читается из тела запроса | Валидировать токены; брать identity из principal |
| T | Tampering | Целостность | Клиент передает `isAdmin: true` или feature flag в теле | Решения на стороне сервера; подписанные данные |
| R | Repudiation | Неотрекаемость | «Я никогда не удалял этот проект», а записи в аудите нет | Структурированный лог аудита |
| I | Information disclosure | Конфиденциальность | Чтение данных чужого тенанта; стек-трейс в 500-м ответе | Фильтр по тенанту; ProblemDetails |
| D | Denial of service | Доступность | Неограниченное тело запроса; регулярка с catastrophic backtracking | Лимиты на размер, timeouts, rate limits |
| E | Elevation of privilege | Авторизация | Роль freelancer дергает эндпоинт только для менеджеров | Policy-based authorization для каждой роли |

**Зачем это нужно.** Ревью кода находит баги в существующих строках. Моделирование угроз находит строки, которых не хватает — например, «эта новая фоновая джоба читает файлы, но кто проверяет, что файл принадлежит workspace?».

**Рецепт на 10 минут для фичи или merge request:**

1. Нарисуй поток данных: акторы, точки входа (HTTP, Kafka, фоновые задачи), хранилища данных, внешние вызовы.
2. Отметь **границы доверия (trust boundaries)** — места, где данные переходят от менее доверенных к более доверенным (браузер → API, API → sidecar, другой сервис → твой консьюмер Kafka).
3. Для каждой стрелки, пересекающей границу, пройдись по шести буквам STRIDE и задай по одному вопросу на каждую.
4. Запиши топ-3 риска и контроль для каждого. Добавь их в описание merge request.

```mermaid
flowchart LR
    U[Browser / API client] -- JWT + JSON --> API[ASP.NET Core API]
    API -- tenant-scoped query --> DB[(MongoDB)]
    API -- user-supplied URL? --> EXT[External site]
    API -- path with workspaceId --> SC[Python sidecar]
    K[Kafka] -- event --> C[Consumer]
    C --> DB
    classDef boundary stroke-dasharray: 5 5
```

Частая ошибка: считать внутренних вызывающих доверенными. Событие Kafka или внутренний HTTP-вызов может нести `accountId`, который пришел от пользователя три прыжка назад. Граница доверия находится там, откуда пришли данные, а не там, откуда пришел сетевой пакет.

Совет: на интервью, если тебя попросят спроектировать фичу, потрать одну минуту на STRIDE вслух. Это дешевый, но очень сильный Senior-сигнал.

---
## 13.3 Мультитенантная изоляция: риск номер один для SaaS

**Концепция.** Smartcat — это мультитенантная система: множество клиентов (workspaces/аккаунтов) делят одни и те же
сервисы и одни и те же коллекции MongoDB. Каждый документ содержит идентификатор тенанта
(`AccountId`, `WorkspaceId`, `TenantId` или подобный). **Изоляция тенантов** означает, что каждое чтение и каждая
запись ограничены тенантом вызывающего.

Классический баг — это **IDOR** (Insecure Direct Object Reference): API принимает id и возвращает
объект без проверки того, что вызывающий имеет право его видеть. Идентификаторы в виде GUID усложняют атаку, но не
исправляют уязвимость — id утекают через URL, логи, публичные ссылки и тикеты в поддержку.

**Почему это номер один.** Большинство других багов вредят одному пользователю. Кросс-тенантное чтение вредит клиенту, который
не сделал ничего плохого, это утечка данных, о которой нужно сообщать, и это уничтожает доверие к B2B-продукту. К тому же это
легко допустить: достаточно одного нового метода в репозитории без фильтра.

### Три формы проверки

1. **Фильтр по тенанту в запросе** — база данных никогда не возвращает данные других тенантов.
2. **Проверка владения после получения** — когда поиск не может включать тенант (например, API
   без скоупа или кэш), сравни тенант в полученном результате.
3. **Предварительная проверка со скоупом перед вызовом без скоупа** — сначала получи список ресурсов вызывающего, затем вызывай
   API деталей только для id из этого списка.

```csharp
// BAD: any authenticated user can read any project if they know the id.
public Task<Project?> GetProjectAsync(Guid projectId, CancellationToken ct) =>
    _projects.Find(x => x.Id == projectId).FirstOrDefaultAsync(ct);

// GOOD (form 1): the tenant comes from the authenticated context, not from the request.
public Task<Project?> GetProjectAsync(Guid projectId, CancellationToken ct)
{
    var accountId = _userContext.GetRequiredAccountId();
    var filter = Builders<Project>.Filter.Eq(x => x.AccountId, accountId)
               & Builders<Project>.Filter.Eq(x => x.Id, projectId);
    return _projects.Find(filter).FirstOrDefaultAsync(ct);
}
```

```csharp
// GOOD (form 2): ownership check after retrieval, for a source that cannot filter by tenant.
var file = await _driveClient.GetFileAsync(driveFileId, ct);
if (file is null || file.WorkspaceId != _userContext.GetRequiredWorkspaceId())
{
    throw new NotFoundException();   // 404, not 403: do not confirm that the id exists
}
```

```csharp
// GOOD (form 3, rule S14): scoped pre-check, then the unscoped detail call.
var ownTms = await _tmClient.ListTmsAsync(accountId, ct);
if (!ownTms.Any(tm => tm.Id == tmId))
{
    throw new ForbiddenException();
}
var details = await _tmClient.GetTmMetadataAsync(tmId, ct);
```

Совет: возвращай **404** для «существует, но не твое», когда сам id является чувствительным. 403-й статус говорит вызывающему:
«этот id реален». Оба варианта допустимы; будь последователен и знай, почему ты выбрал именно этот.

### Правила из реальных прошлых находок

| Правило | Что было найдено | Критичность |
|---|---|---|
| `tenant-filter` | Фильтр запроса MongoDB без `AccountId`/`TenantId` | Critical |
| `ownership-check` | Результат `GetById(id)` не сравнивается с аккаунтом вызывающего | Critical |
| S2 | `workspaceId`, `accountId`, `projectId`, `driveFileId` берутся из запроса и нигде не сравниваются с контекстом аутентификации | BLOCKER |
| S3 | Путь к sidecar или хранилищу использует ключом только `conversationId` — два тенанта могут пересечься или угадать пути | BLOCKER |
| S13 | Маршрут принимает `{workspaceId}` как свободную `string` без валидации формата | BLOCKER |
| S14 | Инструмент принимает `projectId`/`tmId`/`glossaryId` и напрямую вызывает API метаданных без скоупа | BLOCKER |
| S18 | Цепочка кредов `ByUser ?? ByWorkspace ?? ByOrg` останавливается на выключенной или пустой строке | MAJOR |

**S3 — неймспейсы хранилища по тенантам.** Ключ хранилища или путь sidecar вроде `/{conversationId}/{fileName}`
создают один неймспейс для всех тенантов. Включай и тенант, и разговор:

```csharp
// BAD
var path = $"/{conversationId}/{fileName}";

// GOOD: tenant first, then the conversation; each segment validated and encoded (see S9).
var path = $"/{Uri.EscapeDataString(workspaceId)}/{Uri.EscapeDataString(conversationId)}/{Uri.EscapeDataString(fileName)}";
```

**S13 — валидируй формат id тенанта, fail closed.** Свободная строка id утекает в пути, ключи кэша
и строки логов. Валидируй формат на границе:

```csharp
// GOOD: route constraint rejects malformed ids before the action runs.
[HttpGet("workspaces/{workspaceId:guid}/projects")]
public Task<IActionResult> List(Guid workspaceId, CancellationToken ct) => ...;
```

Если каноничный id — не GUID, используй ограничение маршрута `regex(...)` или guard первой строкой, например
`if (!WorkspaceId.IsValid(id)) return BadRequest();`.

**S18 — цепочка кредов.** Этот случай тоньше:

```csharp
// BAD: a disabled user-level credential "wins" and blocks the valid workspace one,
// or an empty row returns a credential with no secret.
var credential = FindByUser(userId) ?? FindByWorkspace(workspaceId) ?? FindByOrg(orgId);

// GOOD: filter inactive and empty entries at every level of the chain.
var credential = FindActive(byUser) ?? FindActive(byWorkspace) ?? FindActive(byOrg);

static Credential? FindActive(IEnumerable<Credential> candidates) =>
    candidates.FirstOrDefault(c => c.IsEnabled && !c.IsEmpty);
```

Влияние на безопасность зависит от направления: иногда баг приводит к отказу в обслуживании, иногда он
использует более широкий скоуп, чем задумывалось. И то, и другое — неверно.

### `auth-all-roles`: каждая роль, не только admin и manager

Проверка прав часто перечисляет роли, которые автор держал в уме. В Smartcat больше принципалов:
менеджеры, админы, фрилансеры/вендоры, внешние пользователи, анонимные пользователи по публичным ссылкам. Правило чеклиста
`auth-all-roles` (Critical) спрашивает: решил ли автор, что получает **каждая** роль?

```csharp
// BAD: freelancers and external users are not mentioned, so they "pass" by default.
if (user.Role is Role.Admin or Role.Manager && !project.AllowEdit) return Forbid();

// GOOD: allow-list. Anything not listed is denied.
if (!CanEdit(user, project)) return Forbid();

static bool CanEdit(User user, Project project) => user.Role switch
{
    Role.Admin or Role.Manager => true,
    Role.Freelancer => project.AssigneeIds.Contains(user.Id),
    _ => false,
};
```

**Как тестировать изоляцию тенантов.** Один тест на точку входа, с двумя тенантами:

```csharp
[Test]
public async Task Should_return_not_found_when_project_belongs_to_another_account()
{
    // Arrange
    var otherAccountProject = await SeedProjectAsync(accountId: OtherAccountId);
    SetCurrentUser(accountId: MyAccountId);

    // Act
    var result = await _service.GetProjectAsync(otherAccountProject.Id, CancellationToken.None);

    // Assert
    Assert.That(result, Is.Null);
}
```

Частая ошибка: тестирование только «счастливого» тенанта. Тест с одним тенантом не может упасть из-за пропущенного
фильтра по тенанту. Второй тенант — это вся суть.

Совет: когда делаешь ревью, ищи в диффе каждый новый `Find(`, `GetById`, `UpdateOne`, `DeleteMany`
и читай фильтр. Это механическая работа, и она находит самый дорогой класс багов.
## 13.4 A01 Broken Access Control: авторизация в ASP.NET Core

### Отсутствие `[Authorize]` на эндпоинтах для записи (S20, `missing-auth-endpoint`)

**Концепция.** Любое действие `POST`/`PUT`/`DELETE`/`PATCH` требует аутентификации и решения об авторизации.
В ASP.NET Core это атрибут `[Authorize]` на экшене или контроллере, либо **fallback policy**,
которая применяется ко всем эндпоинтам без метаданных.

```csharp
// BAD: new write action, no [Authorize], and the actor comes from the body.
[HttpPost("projects/{id:guid}/archive")]
public async Task<IActionResult> Archive(Guid id, ArchiveRequest request)
{
    await _projects.ArchiveAsync(id, archivedByUserId: request.UserId);
    return NoContent();
}

// GOOD: authorized, and the actor identity is taken from the authenticated principal.
[Authorize(Policy = Policies.ProjectManager)]
[HttpPost("projects/{id:guid}/archive")]
public async Task<IActionResult> Archive(Guid id, CancellationToken ct)
{
    await _projects.ArchiveAsync(id, archivedByUserId: User.GetUserId(), ct);
    return NoContent();
}
```

Безопасный дефолт — запрещать всё, если не указано иное:

```csharp
builder.Services.AddAuthorization(options =>
{
    options.FallbackPolicy = new AuthorizationPolicyBuilder()
        .RequireAuthenticatedUser()
        .Build();
});
// Public endpoints now need an explicit [AllowAnonymous], which is easy to see in review.
```

Частая ошибка: `UpdatedByUserId`, `OwnerId`, `ActorId` в request DTO. Это **spoofing**: клиент
сам выбирает, кем он является. Идентичность берется из `User` / контекста пользователя, и никогда из тела запроса.

Совет: `[AllowAnonymous]` переопределяет `[Authorize]` на том же эндпоинте. На ревью относись к каждому новому
`[AllowAnonymous]` как к вопросу, на который нужен ответ.

### Feature flags из тела запроса (S1) и их снепшоты в BSON (S4)

**Концепция.** Feature flag — это замаскированное решение об авторизации: «разрешено ли этому аккаунту использовать
AI PDF processing?». Если флаг присылает клиент, то и решает тоже клиент.

```csharp
// BAD (S1, BLOCKER): the client controls the feature decision.
var enabled = request.AccountFeatures.GetValue<bool>("IsAiPdfProcessingEnabled");

// GOOD: server-side resolution for the authenticated tenant.
var enabled = await _features.IsAiPdfProcessingAvailable(
    _userContext.UserId!, _userContext.WorkspaceId!, _userContext.OrganizationId!);
```

S4 (MAJOR) — это баг с отложенным эффектом той же природы: новое поле типа `IsAiPdfEnabled` в `AgentRun`
или `Conversation`, сохраняемое в MongoDB при создании. Когда админ выключает флаг, в старых запусках
всё ещё остаётся `true`. Вычисляй флаг заново при каждом чтении; background job достает `accountId` и
самостоятельно проверяет флаг.

**В Smartcat:** в `smartcat-ai-agents` серверные флаги живут за
`src/Module/Services/IFeatureService.cs`. Middleware, который читает `account_features` из AG-UI
`forwardedProps` — это задуманная точка входа для подсказок в UI; правило ревью подсвечивает то, что происходит
**дальше по цепочке** (downstream) (решения о доступе на их основе, сохранение снепшотов), а не сам middleware.

### Изменяемый ambient state (S5)

```csharp
// BAD (S5, MAJOR): any code can write the "current tenant" for the whole async flow.
public static class CurrentTenant
{
    public static readonly AsyncLocal<string?> Value = new();
}
```

Почему это проблема с безопасностью: значения `AsyncLocal` просачиваются в дочерние таски и фоновую работу. Значение, заданное
в одном месте, может утечь в работу для другого запроса или быть изменено кодом, который не должен им владеть.
Используй scoped DI (`AddScoped<IUserContext, UserContext>()`) или `HttpContext.Items`, задавая ключ один раз на запрос.
В главе 03 (Async and await) описано, как передается `ExecutionContext`.

**В Smartcat:** `smartcat-ai-agents/src/Module.Mcp/Auth/PlatformUserContext.cs` — это каноничное
представление тенанта. Внутри он действительно использует `AsyncLocal`, но у него есть четкие владельцы (auth middleware для веб-
запросов, task processor для фоновых запусков) и fail-closed метод доступа
`GetRequiredWorkspaceId()`, который кидает исключение при пустом или отсутствующем id. Правило бьет по ad-hoc ambient state
без владельца скоупа. Кросс-тенантные сравнения должны использовать этот контекст.

### CORS и directory listing (Warnings)

`cors-misconfiguration` и `directory-listing` — это Warnings из категории A01 в чек-листе. CORS разбирается вместе с
другими безопасными дефолтами в разделе 13.7.

---
## 13.5 A02 Ошибки криптографии

### Выбирай правильный примитив

Большинство криптографических багов в коде приложений — это «правильный алгоритм, не та задача». Выучи эту таблицу:

| Задача | Используй | Никогда не используй |
|---|---|---|
| Отпечаток целостности несекретных данных | `SHA256.HashData` | `MD5`, `SHA1` для чего-либо связанного с безопасностью |
| Хранение пароля пользователя | ASP.NET Core Identity `PasswordHasher<T>`, PBKDF2, Argon2id | `SHA256(password)`, даже с солью |
| Вывод ключа шифрования из парольной фразы | PBKDF2 (`Rfc2898DeriveBytes.Pbkdf2`) с большим числом итераций, или Argon2id | `SHA256.HashData(passphrase)` |
| Вывод подключей из уже случайного ключа | HKDF (`HKDF.DeriveKey`) | Конкатенация и хеширование вручную |
| Шифрование данных | `AesGcm` (аутентифицированное), или Data Protection API | `DES`, `TripleDES`, `RC2`, `RC4`, AES-ECB, AES-CBC без MAC |
| Аутентификация сообщений | `HMACSHA256` | Обычный хеш от `secret + message` |
| Токены, nonce-значения, идентификаторы, которые нельзя угадать | `RandomNumberGenerator` | `System.Random`, `Guid.NewGuid()` в качестве секрета |
| Сравнение секретов | `CryptographicOperations.FixedTimeEquals` | `==` / `SequenceEqual` (утечка по времени) |

Правила чек-листа: `weak-hash` (Critical), `weak-crypto` (Critical), `random-not-crypto` (Warning).

Почему `System.Random` не подходит для токенов: это быстрый, предсказуемый генератор. Зная несколько его выводов, можно предсказать следующие. `Guid.NewGuid()` на практике случаен в современном .NET, но он не заявлен как секьюрный токен, у него всего 122 случайных бита, а его формат так и просит, чтобы его залогировали.

```csharp
// BAD
var resetToken = new Random().Next().ToString();

// GOOD: 256 bits from the OS cryptographic generator, URL-safe.
var resetToken = WebEncoders.Base64UrlEncode(RandomNumberGenerator.GetBytes(32));
```

### Вывод ключа: никогда не используй `SHA256(passphrase)` (S16)

**Концепция.** У парольной фразы низкая энтропия. Быстрый хеш позволяет злоумышленнику проверять миллиарды вариантов в секунду. Функция вывода ключа (key derivation function, KDF) для паролей намеренно работает медленно и использует соль (salt), чтобы одинаковые парольные фразы давали разные ключи.

```csharp
// BAD (S16, MAJOR): fast hash, no salt, same passphrase = same key everywhere.
var key = SHA256.HashData(Encoding.UTF8.GetBytes(passphrase));
using var aes = Aes.Create();
aes.Key = key;

// GOOD: PBKDF2 with a per-key random salt, stored next to the ciphertext.
byte[] salt = RandomNumberGenerator.GetBytes(16);
byte[] key = Rfc2898DeriveBytes.Pbkdf2(
    password: passphrase,
    salt: salt,
    iterations: 600_000,
    hashAlgorithm: HashAlgorithmName.SHA256,
    outputLength: 32);
```

**PBKDF2 против HKDF** — частый вопрос на собеседованиях:

- **PBKDF2 / Argon2id**: на входе *пароль* (низкая энтропия). Медленные по задумке.
- **HKDF**: на входе уже *надежный случайный ключ* (высокая энтропия). Быстрый, используется для получения нескольких ключей из одного мастер-ключа (параметр `info` разделяет их назначение).

```csharp
// HKDF: one master key, separate keys per purpose.
byte[] encryptionKey = HKDF.DeriveKey(HashAlgorithmName.SHA256, masterKey, 32,
    salt: null, info: "drive-file-encryption-v1"u8.ToArray());
```

Также часть S16: документируй контракт ротации `keyId`. Храни `{keyId, salt, nonce, ciphertext, tag}` вместе, чтобы ты мог расшифровать старые данные после смены ключа.

### Аутентифицированное шифрование с `AesGcm`

```csharp
public static byte[] Encrypt(byte[] key, byte[] plaintext, byte[] associatedData)
{
    var nonce = RandomNumberGenerator.GetBytes(AesGcm.NonceByteSizes.MaxSize); // 12 bytes
    var ciphertext = new byte[plaintext.Length];
    var tag = new byte[16];
    using var aes = new AesGcm(key, tagSizeInBytes: 16);
    aes.Encrypt(nonce, plaintext, ciphertext, tag, associatedData);
    return [.. nonce, .. tag, .. ciphertext];
}
```

Частая ошибка: переиспользование nonce с тем же ключом в GCM. Это ломает конфиденциальность и целостность. Используй случайный 12-байтовый nonce на каждое сообщение (вполне нормально для реалистичного количества сообщений на один ключ) и ротируй ключи.

Совет: на собеседовании ответ «Я бы не стал писать это сам; я бы использовал Data Protection API или схему KMS envelope» звучит сильно — при условии, что ты также сможешь объяснить, что именно делает эта библиотека.

### Зашитые в коде секреты (`hardcoded-secret`, Critical)

```csharp
// BAD
private const string ApiKey = "sk-live-...";
var client = new MongoClient("mongodb://admin:password@...");
```

Секрет в Git утекает навсегда: он остается в истории, форках, кешах CI и локальных клонах. Исправление состоит из двух шагов: **сначала ротируй секрет**, а затем удали его из кода. Простое удаление из кода ничего не исправляет. Где должны лежать секреты, смотри в 13.11.

### TLS: HTTP открытым текстом и отключенная валидация (S8)

```csharp
// BAD (S8, BLOCKER): accepts any certificate, so any man-in-the-middle is accepted.
var handler = new HttpClientHandler
{
    ServerCertificateCustomValidationCallback = HttpClientHandler.DangerousAcceptAnyServerCertificateValidator
};

// ACCEPTABLE ONLY for local development, explicitly gated:
if (env.IsDevelopment())
{
    // Local sidecar uses a self-signed certificate; never enabled outside Development.
    handler.ServerCertificateCustomValidationCallback = HttpClientHandler.DangerousAcceptAnyServerCertificateValidator;
}
```

Лучше, чем это условие (gate): доверяй конкретному development CA или используй `dotnet dev-certs`. Если сертификат на стейджинге сломан, исправь сертификат.

`http-plaintext` (Warning): зашитый `http://` URL к **внешнему** сервису. Локальные адреса — это нормально.

**В Smartcat:** калибровочные заметки говорят, что вызовы во внутренней сети (например, клиент internal integration API по обычному HTTP внутри кластера) сами по себе не являются замечаниями. Замечание — это когда TLS **добавлен, а затем отключен** — это хуже, чем отсутствие TLS, потому что выглядит безопасно.

### Отпечатки секретов (S19, MINOR)

Поле `*Fingerprint` или `*Hash` в секретной сущности, которое не читает ни один код, — это мертвый груз, наводящий на мысль о несуществующей фиче (feature). Выбери одно из направлений: сравнивай отпечатки и пропускай повторное шифрование, если они равны (идемпотентный upsert), или удали это поле. Если оставляешь его, используй HMAC с серверным ключом, а не обычный хеш — обычный хеш короткого ключа API можно сбрутфорсить.

---

## 13.6 A03 Инъекции (и небезопасная десериализация)

**Концепция.** Инъекция происходит, когда **данные** интерпретируются как **код или структура**. Лекарство — это всегда одна и та же идея: держи данные и структуру раздельно. Используй типизированные билдеры и параметры; никогда не собирай структуру из строк.
### NoSQL injection в MongoDB

В MongoDB нет SQL, но есть *язык* запросов (операторы вроде `$ne`, `$gt`, `$where`, `$regex`).
В C# injection принимает четыре формы:

**1. Запросы, склеенные из строк.**

```csharp
// BAD (nosql-injection, Critical): the user string becomes part of the query structure.
// A value containing a quote can close the string and add operators.
var filter = BsonDocument.Parse("{ Email: '" + email + "' }");

// GOOD: typed builder; the value is always a value.
var filter = Builders<User>.Filter.Eq(x => x.Email, email);
```

**2. `$where` и серверный JavaScript.**

```csharp
// BAD: arbitrary JavaScript evaluated per document; also slow (no index).
var filter = new BsonDocument("$where", $"this.Name == '{name}'");
```

В коде приложения почти никогда нет причин использовать `$where`. Используй обычные операторы. Если видишь такое в diff, правильное решение — удалить это.

**3. Подстановка операторов (Operator injection) из JSON от клиента.** Если контроллер принимает сырой `BsonDocument`, `Dictionary<string, object>` или `JsonElement` и передает его драйверу как фильтр, клиент может прислать `{ "$ne": null }` вместо строки и получить совпадение со всеми документами. Привязывай данные к типизированным DTO с типизированными свойствами (`string`, `Guid`, enums). Свойство типа `string` не может содержать объект оператора.

**4. Подстановка имен полей и регулярных выражений (`expression-injection`, Warning).**

```csharp
// BAD: user chooses the field name — they can sort or filter by "PasswordHash".
var sort = Builders<User>.Sort.Ascending(request.SortBy);

// GOOD: map an allow-list of public names to typed fields.
var sort = request.SortBy switch
{
    "name" => Builders<User>.Sort.Ascending(x => x.Name),
    "created" => Builders<User>.Sort.Descending(x => x.CreatedAt),
    _ => throw new BadRequestException("Unsupported sort field."),
};
```

```csharp
// BAD: user text used as a regex — ".*" matches everything, and a nested pattern
// like "(a+)+$" can make the server spend seconds per document (ReDoS).
var filter = Builders<Project>.Filter.Regex(x => x.Name, new BsonRegularExpression(query, "i"));

// GOOD: escape, anchor, limit the length, and keep the tenant filter.
if (query.Length > 100) throw new BadRequestException("Query is too long.");
var pattern = "^" + Regex.Escape(query);
var filter = Builders<Project>.Filter.Eq(x => x.AccountId, accountId)
           & Builders<Project>.Filter.Regex(x => x.Name, new BsonRegularExpression(pattern, "i"));
```

Совет: регулярное выражение с привязкой к началу строки (`^abc`) может использовать индекс; выражение без привязки приводит к сканированию всей коллекции. Безопасность и производительность здесь идут рука об руку. Смотри главу 09 (модели MongoDB, индексы и безопасные миграции).

### Command injection (`command-injection`, Critical)

```csharp
// BAD: the shell interprets the user string.
Process.Start("bash", $"-c \"convert {fileName} out.pdf\"");

// GOOD: no shell; arguments passed as a list; the file name is our own, not the user's.
var psi = new ProcessStartInfo("convert") { UseShellExecute = false };
psi.ArgumentList.Add(localSafePath);
psi.ArgumentList.Add(outputPath);
using var process = Process.Start(psi)!;
```

`ProcessStartInfo.ArgumentList` передает каждый аргумент отдельно, поэтому пробелы и кавычки в значении не могут создать новые аргументы. Но даже в этом случае не передавай имена файлов, выбранные пользователем: сохраняй загруженный файл под сгенерированным именем, а оригинальное имя храни только как метаданные.

### Path traversal (`path-traversal` Critical, S9 MAJOR)

**Концепция.** `../../etc/passwd` в имени файла выходит за пределы целевой папки. В .NET есть вторая ловушка: `Path.Combine` **отбрасывает корень**, если второй аргумент — это абсолютный путь.

```csharp
Path.Combine("/data/uploads", "/etc/passwd");   // returns "/etc/passwd"
Path.Combine("/data/uploads", "../secrets.json"); // returns "/data/uploads/../secrets.json"
```

```csharp
// BAD
var path = Path.Combine(_root, request.FileName);
return File.OpenRead(path);

// GOOD: resolve the full path and check it stays inside the root.
public string ResolveInsideRoot(string root, string relative)
{
    var rootFull = Path.GetFullPath(root).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
    var candidate = Path.GetFullPath(Path.Combine(rootFull, relative));
    if (!candidate.StartsWith(rootFull, StringComparison.Ordinal))
    {
        throw new BadRequestException("Invalid path.");
    }
    return candidate;
}
```

Замыкающий разделитель имеет значение: без него `/data/uploads-evil` прошел бы проверку на `/data/uploads`. Если тебе нужно только имя файла, `Path.GetFileName(input)` отбрасывает все части с директориями.

**S9 для URL-адресов (sidecar-прокси).** Прошлая находка: санитизация проверяла наличие `..` в сырой строке, **до** URL-декодирования. `%2e%2e` проходило проверку и позже становилось `..`. Правильный порядок:

1. Сначала URL-декодирование.
2. Разбить на сегменты.
3. Отклонить любой сегмент, если это `..`, `.`, пустая строка или содержит `/` либо `\`.
4. Перекодировать каждый сегмент с помощью `Uri.EscapeDataString` и склеить обратно.

```csharp
public static string SafeRelativePath(string rawPath)
{
    var decoded = Uri.UnescapeDataString(rawPath);
    var segments = decoded.Split('/');
    foreach (var segment in segments)
    {
        if (segment is "" or "." or ".." || segment.Contains('\\'))
        {
            throw new BadRequestException("Invalid path segment.");
        }
    }
    return string.Join('/', segments.Select(Uri.EscapeDataString));
}
```

**В Smartcat:** `smartcat-ai-agents/src/Module/Agents/PdfTranslation/SidecarHttpProxy.cs` — это транзитный прокси к Python PDF sidecar. Скилл для ревью указывает это место как такое, где раньше обитали path traversal и TLS shortcuts, поэтому изменения там требуют особого внимания.

### Log injection (`log-injection`, Warning)

Если пользовательская строка с переносом строки попадает в обычный текстовый лог, атакующий может подделать фальшивую строку лога ("User admin logged in"). Структурированное логирование (structured logging) помогает, потому что значения там — это параметры:

```csharp
// BAD: interpolation builds the message; the value is not a separate field (also CA2254).
_logger.LogInformation($"Login failed for {userName}");

// GOOD: message template; sinks store userName as a field.
_logger.LogInformation("Login failed for {UserName}", userName);
```

Обычные текстовые консольные стоки (console sinks) все еще могут распечатать перенос строки. Для значений от пользователей используй параметры шаблона и избегай их вставки в сам текст сообщения.

### Unsafe deserialization (формально A08)

```csharp
// BAD: the JSON chooses the .NET type to create — a known remote code execution vector.
var settings = new JsonSerializerSettings { TypeNameHandling = TypeNameHandling.All };
var obj = JsonConvert.DeserializeObject(body, settings);
```

Правила:

- Никогда не используй `TypeNameHandling`, отличное от `None`, для данных, которые ты не контролируешь полностью. Если нужен полиморфизм, используй `SerializationBinder` с белым списком (allow-list) или `[JsonDerivedType]` из System.Text.Json с явными дискриминаторами типов.
- `BinaryFormatter` устарел, а начиная с .NET 9 его реализация удалена (будет выброшено исключение). Рассматривай любое его использование в старом коде как уязвимость (finding).
- В MongoDB дискриминатор C#-драйвера (`_t`) мапится только на зарегистрированные class maps. Тем не менее, не десериализуй отправленный клиентом BSON в `object`.

### Untrusted JSON (S6, MAJOR)

```csharp
// BAD: throws InvalidOperationException when the value is a string "true" or null → 500.
var enabled = element.GetProperty("enabled").GetBoolean();

// GOOD: check ValueKind first; treat anything unexpected as "not set".
var enabled = element.TryGetProperty("enabled", out var value)
              && value.ValueKind == JsonValueKind.True;
```

Также задавай `JsonSerializerOptions.MaxDepth` (например, 32) для ненадежного ввода. По умолчанию стоит 64; глубоко вложенный ввод тратит стек и CPU, а меньший лимит делает контракт явным.

Частая ошибка: думать, что «оно только бросает исключение, значит это безопасно». Исключение превращается в 500-ю ошибку, 500-я может слить детали (13.7), а атакующий, который может завалить любой запрос, получает дешевый отказ в обслуживании (denial of service).

---
## 13.7 A05 Security misconfiguration и безопасные настройки по умолчанию в ASP.NET Core

### Не возвращай внутренние данные (`stack-trace-exposure` Critical, `debug-info-exposed` Warning)

```csharp
// BAD: stack trace, file paths, connection details, Mongo error text — all public.
catch (Exception ex)
{
    return StatusCode(500, ex.ToString());
}

// GOOD: central handler, ProblemDetails, a correlation id, details only in logs.
builder.Services.AddProblemDetails();
builder.Services.AddExceptionHandler<GlobalExceptionHandler>();
app.UseExceptionHandler();

public sealed class GlobalExceptionHandler(ILogger<GlobalExceptionHandler> logger) : IExceptionHandler
{
    public async ValueTask<bool> TryHandleAsync(HttpContext context, Exception exception, CancellationToken ct)
    {
        logger.LogError(exception, "Unhandled exception. TraceId {TraceId}", context.TraceIdentifier);
        context.Response.StatusCode = StatusCodes.Status500InternalServerError;
        await context.Response.WriteAsJsonAsync(new ProblemDetails
        {
            Status = 500,
            Title = "Unexpected error.",
            Extensions = { ["traceId"] = context.TraceIdentifier },
        }, ct);
        return true;
    }
}
```

`ex.Message` тоже представляет риск, когда может содержать внутренние данные: `InnerException.Message` от драйвера базы может включать имена хостов или фрагменты запросов. Сообщения валидации, которые ты пишешь специально для клиента, возвращать безопасно.

`sensitive-field-serialized` (Warning): DTO ответа, который раскрывает `PasswordHash`, внутренний секрет, системный идентификатор или сырой exception. Решение: используй отдельные DTO для ответов; никогда не сериализуй доменную сущность или сущность хранилища напрямую. `default-credentials` (Warning): шаблонные значения вроде `admin/admin` или `changeme`, оставленные в конфиге.

### HTTPS, HSTS и forwarded-заголовки

```csharp
if (!app.Environment.IsDevelopment())
{
    app.UseHsts();          // tells browsers: only HTTPS for this host, for max-age
}
app.UseHttpsRedirection();
```

За ingress, который терминирует TLS, приложение видит обычный HTTP. Настрой `ForwardedHeadersOptions`, указав известные сети proxy, чтобы `Request.Scheme` определялся правильно. Не доверяй заголовкам `X-Forwarded-*` из любого источника: открытый конфиг позволяет клиенту подделать свой IP-адрес и схему.

### CORS (`cors-misconfiguration`, Warning)

```csharp
// BAD: reflects any origin AND allows cookies — any site can call the API as the user.
policy.SetIsOriginAllowed(_ => true).AllowCredentials();

// GOOD: explicit allow-list from configuration.
builder.Services.AddCors(o => o.AddPolicy("Frontend", policy => policy
    .WithOrigins(corsOptions.AllowedOrigins)
    .WithMethods("GET", "POST", "PUT", "DELETE")
    .WithHeaders("Content-Type", "Authorization")
    .AllowCredentials()));
```

Обрати внимание: `AllowAnyOrigin()` вместе с `AllowCredentials()` выбросит исключение при запуске — фреймворк блокирует такую комбинацию. Тогда люди используют `SetIsOriginAllowed(_ => true)`, чтобы «починить» ошибку, что создает ту же самую дыру, но уже без защиты. CORS — это фича браузера; она не защищает API от вызовов server-to-server. Это не контроль доступа.

### Antiforgery (CSRF)

CSRF (cross-site request forgery): другой сайт заставляет браузер отправить запрос с куками пользователя. Это имеет значение, когда **аутентификация работает через куки**. Если используется bearer-токен в заголовке `Authorization`, браузер не прикрепляет его автоматически, поэтому CSRF в таком виде не работает.

```csharp
builder.Services.AddAntiforgery();
app.UseAntiforgery();   // .NET 8+: validates tokens for form posts on endpoints that require it
```

В качестве второго слоя защиты также используй куки с `SameSite=Lax` или `Strict`.

**В Smartcat:** монолит содержит отдельные antiforgery-тесты для эндпоинтов Admin, например `smartcat/WebApplication/Tests/AdminApp.WebModule.Tests/Controllers/AgentPlatformMcpCreateDraftAntiforgeryTests.cs`. Это хороший паттерн: свойство безопасности, которое легко потерять при рефакторинге, покрывается тестом.

### Data Protection

ASP.NET Core Data Protection шифрует auth-куки, antiforgery-токены и вообще всё, что ты защищаешь с помощью `IDataProtector`. По умолчанию ключи хранятся локально. Если реплик несколько, у каждого пода будут свои ключи, и куки начнут рандомно отваливаться после рестарта или при запросе на другой под.

```csharp
builder.Services.AddDataProtection()
    .SetApplicationName("project-tasks")         // same name on every replica
    .PersistKeysToStackExchangeRedis(redis, "DataProtection-Keys");
```

Выбирай общее хранилище ключей, по возможности защищай ключи в состоянии покоя (at rest) и не шарь одно и то же имя приложения между не связанными друг с другом сервисами.

### Лимиты на размер тела запроса: отказ в обслуживании (S7, S22)

```csharp
// BAD (S7): buffers the whole body in memory, no size check.
context.Request.EnableBuffering();
using var reader = new StreamReader(context.Request.Body);
var body = await reader.ReadToEndAsync();

// BAD (S22): proxy copies an arbitrary upload into a MemoryStream.
var buffer = new MemoryStream();
await Request.Body.CopyToAsync(buffer);
```

```csharp
// GOOD: per-route cap and a 413 response; stream instead of buffering.
const long MaxBytes = 10 * 1024 * 1024;
if (context.Request.ContentLength is null or > MaxBytes)
{
    context.Response.StatusCode = StatusCodes.Status413PayloadTooLarge;
    return;
}
context.Features.Get<IHttpMaxRequestBodySizeFeature>()!.MaxRequestBodySize = MaxBytes;
await context.Request.Body.CopyToAsync(upstreamStream, context.RequestAborted); // stream, do not buffer
```

`ContentLength` может отсутствовать (chunked transfer), поэтому не доверяй только ему; фича Kestrel проверяет лимит прямо во время чтения. Для MVC-экшенов используй `[RequestSizeLimit(...)]` и `[RequestFormLimits(MultipartBodyLengthLimit = ...)]`. Глобальный дефолт Kestrel — около 30 МБ, поэтому устанавливай меньшие лимиты для роутов, которым не нужны большие тела запросов. Если тебе все же нужно буферизировать данные, используй `EnableBuffering(bufferThreshold, bufferLimit)` с явными числами, никогда не передавай `int.MaxValue`.

Почему S7/S22 относятся к безопасности: память шарится между всеми тенантами на поде. Один большой запрос может выжрать всю память пода и положить сервис для всех.

### Обработчики событий JWT прямо в startup (S21, MAJOR)

Лямбду на 40 строк в `OnMessageReceived` внутри `Program.cs` сложно тестировать и ревьюить, а баги авторизации прячутся как раз в коде, который никто не тестирует. Выноси её:

```csharp
builder.Services.AddScoped<JwtBearerEventHandler>();
builder.Services.AddAuthentication().AddJwtBearer(o => o.EventsType = typeof(JwtBearerEventHandler));

public sealed class JwtBearerEventHandler : JwtBearerEvents
{
    public override Task MessageReceived(MessageReceivedContext context)
    {
        // Reads the token from the custom header when the Authorization header is absent.
        context.Token ??= context.Request.Headers["X-Token"].FirstOrDefault();
        return Task.CompletedTask;
    }
}
```

Теперь у `MessageReceived` есть юнит-тест, а startup-файл остается декларативным.
## 13.8 A07 Ошибки идентификации и аутентификации

### Валидируй JWT, а не просто декодируй (`jwt-not-validated`, Critical)

```csharp
// BAD: reads claims, checks nothing. Anyone can create this token.
var token = new JwtSecurityTokenHandler().ReadJwtToken(raw);
var userId = token.Claims.First(c => c.Type == "sub").Value;
```

`ReadJwtToken` только парсит; он **не** проверяет подпись, издателя (issuer), аудиторию или срок действия. Используй middleware для аутентификации со строгими параметрами:

```csharp
builder.Services.AddAuthentication(JwtBearerDefaults.AuthenticationScheme)
    .AddJwtBearer(options =>
    {
        options.Authority = authOptions.Authority;
        options.TokenValidationParameters = new TokenValidationParameters
        {
            ValidateIssuer = true,
            ValidIssuer = authOptions.Issuer,
            ValidateAudience = true,
            ValidAudience = authOptions.Audience,
            ValidateLifetime = true,
            ValidateIssuerSigningKey = true,
            ValidAlgorithms = [SecurityAlgorithms.RsaSha256],
            ClockSkew = TimeSpan.FromMinutes(1),
        };
    });
```

`ValidAlgorithms` блокирует подмену алгоритмов (например, токен, который заявляет `alg: none` или меняет RSA на HMAC). Значение `ClockSkew` по умолчанию — 5 минут; уменьши его, если твои часы синхронизированы.

### Base64URL, а не Base64 (S12, BLOCKER)

У JWT есть три части, разделенные точками. Каждая часть — это **Base64URL**: `-` и `_` вместо `+` и `/`, и никакого выравнивания (padding) с помощью `=`.

```csharp
// BAD: fails with FormatException on many real tokens (depends on the content!),
// and the usual "fix" is a hand-made replace that has its own bugs.
var payloadJson = Encoding.UTF8.GetString(Convert.FromBase64String(raw.Split('.')[1]));

// GOOD
var payloadJson = Base64UrlEncoder.Decode(raw.Split('.')[1]);   // Microsoft.IdentityModel.Tokens
```

Почему это BLOCKER, хотя оно «всего лишь» падает: падение зависит от содержимого токена, поэтому оно проявляется у одних пользователей и не проявляется у других, и всё это происходит в пути авторизации. Тесты с одним примером токена проходят. Но лучше всего вообще не парсить JWT руками.

**В Smartcat:** review skill указывает на платформенный ридер токенов в `smartcat-ai-agents` (в `src/Module/Auth/`) как на место, где живет обработка Base64URL. Баги там ломают аутентификацию для всех, поэтому изменения в нем требуют отдельного внимания ревьюера.

### Сессии и токены

- `session-not-invalidated` (Warning): логаут должен инвалидировать сессию или refresh-токен на сервере. Удалить куки на клиенте недостаточно, если токен остается валидным.
- Короткоживущие access-токены + отзываемые refresh-токены — это стандартный компромисс.
- `insecure-token-storage` (Warning, front end): смотри 13.12.

Частая ошибка: принимать токен из query string (`?access_token=...`). Query strings логируются прокси-серверами и сохраняются в истории браузера. Принимай его только там, где этого требует протокол (например, при хендшейках WebSocket/SSE), и держи его подальше от логов.

---

## 13.9 A09 Ошибки логирования и мониторинга

Три проверки, все — Warnings, и одно правило из списка прошлых находок (past-findings):

| Check | Problem | Fix |
|---|---|---|
| `audit-missing` | Платеж, удаление аккаунта, изменение прав, событие аутентификации или экспорт без структурированной audit-записи | Audit-событие с указанием actor, tenant, target, action, result, time |
| `pii-in-logs` | Email, имя, телефон, содержимое документа в сообщении лога | Логируй id, а не значения; маскируй там, где нужно |
| `exception-swallowed-silently` | Пустой `catch`, или `catch` без логирования | Логируй с контекстом или позволяй исключению всплыть (propagate) |
| S11 (MINOR) | `response.Content`, `responseBody` или текст пользовательского документа логируется на уровне Information+ | Логируй status code, длительность, request id; тела (bodies) — максимум на уровне Debug, за guard'ами |

```csharp
// BAD
_logger.LogInformation("Invited {Email} with token {Token}", email, inviteToken);
_logger.LogWarning("Upstream failed: {Body}", await response.Content.ReadAsStringAsync(ct));

// GOOD
_logger.LogInformation("Invitation created {InvitationId} for account {AccountId}", invitationId, accountId);
_logger.LogWarning("Upstream failed {StatusCode} in {ElapsedMs} ms, request {RequestId}",
    (int)response.StatusCode, elapsed.TotalMilliseconds, requestId);

if (_logger.IsEnabled(LogLevel.Debug))
{
    _logger.LogDebug("Upstream body {Body}", Truncate(body, 2_000));
}
```

Почему логи — это тема безопасности в обоих направлениях:

- **Слишком много** в логах: логи улетают в центральное хранилище, доступ к которому шире, чем к базе данных, с долгим хранением, иногда к третьим лицам. PII там — это инцидент приватности. В Smartcat содержимым являются документы клиентов, Translation Memory и глоссарии — это клиентские данные, а не «отладочная информация».
- **Слишком мало**: без audit trail ты не сможешь ответить на вопрос «кто изменил это разрешение?» (STRIDE R), а без залогированных security-исключений ты не увидишь атаку в процессе.

```csharp
// BAD: the security failure disappears.
try { await _tokenValidator.ValidateAsync(token, ct); }
catch { }

// GOOD: log the fact (not the token), then fail closed.
catch (SecurityTokenException ex)
{
    _logger.LogWarning(ex, "Token validation failed for client {ClientId}", clientId);
    return Results.Unauthorized();
}
```

**В Smartcat:** изменения фиче-флагов аудируются в audit service (смотри skill `backend-smartcat-audit-feature-history`). Это модель для `audit-missing`: выделенное, доступное для запросов хранилище с actor и scope, а не произвольная строка лога.

---
## 13.10 A10 Server-Side Request Forgery (SSRF)

**Концепция.** SSRF означает, что злоумышленник заставляет **твой сервер** отправить запрос на выбранный им URL. Твой
сервер находится внутри сети: он имеет доступ к внутренним сервисам, эндпоинту метаданных облака
(`169.254.169.254`), админским портам, localhost. Фичи, принимающие URL, несут риск: webhooks, «импорт
по URL», превью ссылок, коннекторы или инструмент AI-агента, который скачивает страницу.

```csharp
// BAD (ssrf-user-url, Critical)
var response = await _httpClient.GetAsync(request.SourceUrl, ct);
```

### Эшелонированная защита

1. **Allow-list** там, где это возможно: известные хосты, только `https`, только стандартные порты.
2. **Парси через `Uri`**, требуй `Uri.IsAbsoluteUri` и схему `https`; отклоняй данные пользователя
   (`user@host`).
3. **Не ходи по редиректам автоматически** (`ssrf-redirect`, Warning): разрешенный хост может перенаправить
   на внутренний. Ставь `AllowAutoRedirect = false` и проверяй каждый `Location` самостоятельно.
4. **Проверяй IP во время подключения**, а не только имя хоста при вводе (`ssrf-dns-rebind`,
   Warning). DNS rebinding: имя резолвится в публичный IP при валидации, а при
   подключении — в `10.0.0.5`. Это баг типа time-of-check / time-of-use.
5. **Правила исходящего сетевого трафика (egress)** как последний рубеж: pod не должен иметь доступ к тому, что ему не нужно.

```csharp
var handler = new SocketsHttpHandler
{
    AllowAutoRedirect = false,
    ConnectTimeout = TimeSpan.FromSeconds(5),
    ConnectCallback = async (context, ct) =>
    {
        var addresses = await Dns.GetHostAddressesAsync(context.DnsEndPoint.Host, ct);
        if (addresses.Length == 0 || addresses.Any(IsBlocked))
        {
            throw new HttpRequestException("Destination is not allowed.");
        }

        var socket = new Socket(SocketType.Stream, ProtocolType.Tcp) { NoDelay = true };
        try
        {
            // Connect to the address we checked, not a fresh DNS answer.
            await socket.ConnectAsync(addresses[0], context.DnsEndPoint.Port, ct);
            return new NetworkStream(socket, ownsSocket: true);
        }
        catch
        {
            socket.Dispose();
            throw;
        }
    },
};

static bool IsBlocked(IPAddress address)
{
    if (address.IsIPv4MappedToIPv6) address = address.MapToIPv4();
    if (IPAddress.IsLoopback(address) || address.IsIPv6LinkLocal || address.IsIPv6SiteLocal
        || address.IsIPv6UniqueLocal || address.Equals(IPAddress.Any) || address.Equals(IPAddress.IPv6Any))
    {
        return true;
    }
    if (address.AddressFamily != AddressFamily.InterNetwork) return false;
    var b = address.GetAddressBytes();
    return b[0] == 10                                  // 10.0.0.0/8
        || b[0] == 127                                 // loopback
        || b[0] == 0                                   // "this network"
        || (b[0] == 172 && b[1] is >= 16 and <= 31)   // 172.16.0.0/12
        || (b[0] == 192 && b[1] == 168)                // 192.168.0.0/16
        || (b[0] == 169 && b[1] == 254)                // link-local, cloud metadata
        || (b[0] == 100 && b[1] is >= 64 and <= 127);  // carrier-grade NAT, often internal
}
```

Регистрируй этот хендлер для **именованного** `HttpClient`, который используется только для пользовательских URL, чтобы внутренние
клиенты сохранили свою обычную конфигурацию. Смотри главу 05 (ASP.NET Core) про `IHttpClientFactory`.

Частая ошибка: deny-list из строк (`if (url.Contains("localhost"))`). Есть много способов записать
один и тот же адрес (`127.1`, десятичные IP, IPv6, DNS-имена, которые резолвятся в приватные диапазоны). Проверяй
разрешенный IP-адрес, а не текст.

Совет: также ограничивай размер ответа и timeout. URL, который возвращает бесконечный поток — это DoS в форме SSRF.

---

## 13.11 Управление секретами

**Концепция.** Секрет — это всё, что дает доступ: API-ключи, строки подключения с паролями,
ключи подписи, ключи шифрования, креды для S2S. Правила:

1. Никогда в исходном коде, никогда в commit-нутом конфиге (`hardcoded-secret`, Critical).
2. Инжектятся в рантайме платформой (секреты Kubernetes, vault), читаются через конфигурацию.
3. Типизируются и валидируются при старте (S10, S17).
4. Могут быть заменены (rotatable) без изменения кода; при утечке ротируются немедленно.
5. Никогда не логируются, не возвращаются в ответе, не хранятся в front-end бандле.

### Типизированные опции, валидируемые при старте (S10 MINOR, S17 MAJOR)

```csharp
// BAD (S10): raw IConfiguration in business logic; typos fail at runtime, on the first request.
public sealed class Encryptor(IConfiguration config)
{
    private readonly string _key = config["Encryption:Key"]!;
}

// BAD (S17): the "config check" runs inside a service method, so a broken deployment looks healthy.
```

```csharp
// GOOD: strongly typed, validated, fail fast at startup.
public sealed class EncryptionOptions
{
    [Required, MinLength(44)] public string MasterKey { get; init; } = "";
    [Required] public string KeyId { get; init; } = "";
}

builder.Services.AddOptions<EncryptionOptions>()
    .Bind(builder.Configuration.GetSection("Encryption"))
    .ValidateDataAnnotations()
    .Validate(o => IsBase64(o.MasterKey), "Encryption:MasterKey must be base64.")
    .ValidateOnStart();

public sealed class Encryptor(IOptions<EncryptionOptions> options) { /* ... */ }
```

Зачем падать быстро (fail fast): pod с отсутствующим ключом, который стартует, проходит проверки здоровья и падает на первом реальном
запросе, хуже, чем pod, который так и не перешел в состояние ready. В последнем случае rollout останавливается, старая версия продолжает
работать, а строка в логах точно говорит тебе, какого ключа не хватает.

**В Smartcat:** сервисы используют слоистую JSON-конфигурацию (`.configurations/common.json` →
`.configurations/{environment}/common.json` → локальный `override.dev.json`, который добавлен в gitignore). В
deployed-окружениях значения секретов, насколько показывают исходники этой книги, предоставляются через
секреты Kubernetes и накладываются поверх. Отсюда следуют два практических правила: файл-шаблон, вроде
`override.dev.template.json`, должен содержать только плейсхолдеры (`default-credentials`), а новый
ключ конфигурации для продакшена должен присутствовать в конфигурации каждого продакшен-региона. Смотри
главу 05 (ASP.NET Core) и главу 06 (Architectural patterns at Smartcat) про слои конфигурации.

### Локальная разработка

Используй `dotnet user-secrets` или git-ignored файл с переопределениями. Перед каждым commit'ом проверяй, чтобы реальное значение
не попало в отслеживаемый файл. Если секрет был запушен, считай его скомпрометированным: ротируй его, а затем почисти
историю, если того требует политика.

### Фронтенд-бандлы

Все, что есть в front-end бандле, публично. В Vite каждое значение `import.meta.env.VITE_*` встраивается
прямо в JavaScript. Поэтому `VITE_API_KEY` — это опубликованный ключ (правило FS4). Секреты остаются на
бэкенде; браузер вызывает эндпоинт на бэкенде, который хранит секрет.

---
## 13.12 Кроссовер с фронтендом: XSS и токены в storage

Бэкендера часто спрашивают об этом на full-stack ревью:

| Правило | Плохой паттерн | Решение | Серьезность |
|---|---|---|---|
| FS1 | `v-html` привязан к выводу LLM, результату `marked(...)`, HTTP-ответу или пользовательскому вводу | `DOMPurify.sanitize(...)` в одном общем хелпере | BLOCKER |
| FS2 | `el.innerHTML = ...`, `document.write(...)` | Биндинги фреймворка; санитизация, когда нужен HTML | BLOCKER |
| FS3 | Литералы API-ключей в `*.ts` / `*.vue` | Прокси на бэкенде | BLOCKER |
| FS5 | URL-адреса, собранные конкатенацией строк из пользовательского ввода; `window.location.href = userValue` | `new URL(...)` + allow-list путей | MAJOR |
| FS9 / `insecure-token-storage` | Токены в `localStorage` / `sessionStorage` | `httpOnly` cookie, или только в памяти | MAJOR / Warning |
| FS10 | `DOMPurify.sanitize(html)` без явного конфига с allow-list | Хелпер с `ALLOWED_TAGS` / `ALLOWED_ATTR` | MINOR |

**Почему токены в `localStorage` — это проблема.** Любой скрипт на странице может прочитать `localStorage`. Один баг XSS — в твоем коде или в любой зависимости — и у атакующего есть токен, который он может использовать со своей машины. Скрипты не могут прочитать `httpOnly` cookie. XSS по-прежнему опасен и с cookie, но атакующий должен действовать внутри браузерной сессии жертвы, что сильно его ограничивает. Из-за cookie возвращается CSRF, поэтому antiforgery и `SameSite` (13.7) идут в паре с этим выбором.

**Почему markdown от LLM — это источник XSS.** Вывод модели может содержать HTML, а модель может следовать инструкциям из прочитанного ею контента (prompt injection). Относись к выводу LLM точно так же, как к пользовательскому вводу.

**Бэкенд-часть XSS:** правильно задавай `Content-Type` (`application/json`, а не `text/html`) для ответов API, отправляй `X-Content-Type-Options: nosniff` и используй Content Security Policy для страниц, которые ты раздаешь.

---

## 13.13 Гигиена зависимостей и supply-chain

Твой код — это малая часть того, что крутится в продакшене. Пакеты NuGet и npm, базовые образы и утилиты сборки — это код, который ты не ревьюил. (OWASP 2021 A06 / A08.)

### Уязвимые пакеты

```bash
dotnet list package --vulnerable --include-transitive
```

Начиная с .NET 8, `dotnet restore` запускает **NuGet Audit** и сообщает об известных уязвимостях в виде ворнингов (от `NU1901` до `NU1904` в зависимости от severity). Сделай так, чтобы билд падал при наличии high и critical проблем:

```xml
<PropertyGroup>
  <NuGetAudit>true</NuGetAudit>
  <NuGetAuditMode>all</NuGetAuditMode>      <!-- include transitive packages -->
  <NuGetAuditLevel>moderate</NuGetAuditLevel>
  <WarningsAsErrors>$(WarningsAsErrors);NU1903;NU1904</WarningsAsErrors>
</PropertyGroup>
```

Транзитивная уязвимость фиксится добавлением прямой ссылки на пропатченную версию (при использовании Central Package Management — `CentralPackageTransitivePinningEnabled`), а не ожиданием обновления родительского пакета.

### Pre-release и плавающие версии

| Паттерн | В чем риск | О чем спросить на ревью |
|---|---|---|
| `Version="2.0.0-beta.3"` в продакшен-сервисе | Нет гарантий стабильности и фиксов безопасности; может быть заброшен | Почему стабильной версии недостаточно? Кто отвечает за апгрейд? |
| `Version="1.*"` (плавающая) | Новая загрузка меняет твой билд без диффа | Пиннуть точные версии; использовать lock-файлы |
| Внутренний форк, например `x.y.z-company.N` | По SemVer это pre-release; нормально, если есть оунер | Есть ли оунер, причина и план возврата к upstream? |
| Новый пакет с малым числом скачиваний и одним мейнтейнером | Typosquatting, риск перехвата пакета (takeover) | Это настоящий пакет? Можем ли мы обойтись без него? |

### Целостность билда

- **Lock-файлы** (`packages.lock.json` с `RestorePackagesWithLockFile` и `--locked-mode` в CI) делают restore воспроизводимым.
- **Package Source Mapping** в `nuget.config` привязывает каждый префикс пакета к одному фиду. Это предотвращает *dependency confusion*: когда публичный пакет называется так же, как твой внутренний.
- **Central Package Management** (`Directory.Packages.props`) дает единое место, где можно смотреть и патчить версии.
- Базовые образы: пиннить по дайджесту или конкретному тегу; регулярно пересобирать для накатывания патчей ОС.

### S15: мертвый код из-за merge конфликтов (MAJOR)

Он находится в списке правил безопасности не просто так: осиротевшие методы, ветки после `return`/`throw` и файлы вроде `*Old.cs` или `*Backup.cs` оставляют старую, не прошедшую ревью логику в бинарнике. Старый контроллер, на который все еще роутятся запросы — это эндпоинт, за которым никто не следит. Удали это; история останется в Git.

**В Smartcat:** навыки ревью говорят ревьюеру прочитать файл прошлых инцидентов репозитория (обычно `.claude-review/past-incidents.md` или `policies/past-incidents.yaml`), если он есть, и сослаться на оригинальный merge request или тикет, когда находка совпадает с ним. Именно так каждый репозиторий поддерживает историю своих багов активной на ревью.

---
## 13.14 Как тестировать требования безопасности

Тесты безопасности — это обычные тесты, которые проверяют негативное свойство: «этого **не** должно произойти».

| Риск | Идея теста | Уровень |
|---|---|---|
| Изоляция tenant'ов / IDOR | Создай двух tenant'ов; сделай запрос от лица tenant A к id, принадлежащему tenant B; ожидай 404/403 и отсутствие записи | Unit + integration |
| Отсутствие `[Authorize]` | Архитектурный тест: каждый action контроллера с `[HttpPost/Put/Delete/Patch]` имеет `[Authorize]` (или он есть на контроллере) | Convention test |
| Каждая роль | Параметризованный тест для всех ролей (`[TestCase(Role.Freelancer)]`, ...) с ожидаемым результатом для каждой роли | Unit |
| Подмена актора (actor spoofing) | Отправь тело запроса с другим `UserId`; проверь, что сохраненный актор — это principal из токена | Integration |
| Feature flag из тела запроса | Отправь флаг `true` в теле, тогда как на сервере он `false`; ожидай отказ | Unit |
| NoSQL / regex injection | Ввод с кавычками, `$ne`, `.*`, очень длинными строками; ожидай точного совпадения или 400 | Unit |
| Path traversal | `../`, `%2e%2e/`, абсолютные пути, `\`; ожидай отказ | Unit (чистая функция) |
| SSRF | URL к `127.0.0.1`, `169.254.169.254`, `[::1]`, редирект на приватный IP; ожидай отказ | Unit для `IsBlocked`, integration для хендлера |
| Лимиты тела запроса | Запрос больше лимита; ожидай 413, потребление памяти не растет | Integration |
| JWT | Протухший, неверный audience, неверный issuer, `alg: none`, токен с символами `-`/`_` | Integration |
| Ошибки | Спровоцируй exception; проверь, что в ответе нет stack trace, но есть trace id | Integration |
| Конфиг | Запусти хост без секрета; ожидай падение при старте | Integration |
| Antiforgery | POST без токена на endpoint формы с cookie-аутентификацией; ожидай 400 | Integration |

```csharp
// Convention test: no write action without authorization metadata.
[Test]
public void Write_actions_should_require_authorization()
{
    var writeVerbs = new[] { typeof(HttpPostAttribute), typeof(HttpPutAttribute),
                             typeof(HttpDeleteAttribute), typeof(HttpPatchAttribute) };

    var offenders = typeof(ProjectsController).Assembly.GetTypes()
        .Where(t => typeof(ControllerBase).IsAssignableFrom(t) && !t.IsAbstract)
        .SelectMany(t => t.GetMethods(BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly)
            .Where(m => writeVerbs.Any(v => m.IsDefined(v, inherit: true)))
            .Where(m => !m.IsDefined(typeof(AuthorizeAttribute), true)
                     && !t.IsDefined(typeof(AuthorizeAttribute), true))
            .Select(m => $"{t.Name}.{m.Name}"))
        .ToList();

    Assert.That(offenders, Is.Empty);
}
```

Этот тест проверяет только атрибуты — структуру, а не приватное состояние, — поэтому он не нарушает правило против использования рефлексии для доступа к непубличным членам (см. главу 10, Unit and integration testing).

```csharp
// Path traversal: pure function, many cases, cheap.
[TestCase("../secrets.json")]
[TestCase("%2e%2e/secrets.json")]
[TestCase("a/../../b")]
[TestCase("a\\b")]
[TestCase("")]
public void Should_reject_unsafe_path(string raw)
{
    // Act
    var act = () => PathGuard.SafeRelativePath(raw);

    // Assert
    Assert.That(act, Throws.TypeOf<BadRequestException>());
}
```

Совет: фикс безопасности без теста — это фикс, который может удалить следующий рефакторинг. На ревью проси добавить негативный тест в этот же MR.

---

## 13.15 Безопасность на code-review интервью

На многих интервью тебе дают 50–150 строк и просят: «сделай ревью». Интервьюер смотрит на твой **порядок** и твои **приоритеты** больше, чем на общее количество найденных проблем.

### Фиксированный порядок проверки

1. **Identity** — откуда приходит пользователь? Есть ли `[Authorize]`? Актор берется из principal или из тела запроса?
2. **Tenant** — каждый запрос и каждый id из реквеста: фильтруется или проверяется на ownership?
3. **Ввод → структура** — любая строка, которая превращается в запрос, путь, команду, URL, regex, имя типа?
4. **Вывод** — что возвращается клиенту? Исключения, внутренние поля, данные других пользователей?
5. **Секреты и криптография** — хардкод-литералы, слабые алгоритмы, `Random`, отключенный TLS?
6. **Логи и аудит** — PII, токены, тела запросов? Есть ли аудит для критически важных действий? Проглоченные исключения?
7. **Ресурсы** — размер тела запроса, бесконечные циклы или страницы, таймауты, стоимость regex?

Потом, и только потом — стиль и нейминг. Проговаривай этот порядок вслух; это показывает системный подход.

### Как сообщать о находке

Используй тот же формат, что и в реальном комментарии на ревью: локация, проблема, влияние, решение, серьезность.

> `ProjectsController.cs:42` — `GetById(id)` читает проект без фильтра по аккаунту. Любой аутентифицированный пользователь может прочитать проект любого workspace по id (кросс-tenant утечка данных). Добавь `AccountId` из контекста пользователя в фильтр, возвращай 404 при несовпадении, и добавь тест с двумя tenant'ами. Critical / BLOCKER.

### Калибруй, не завышай оценки

- Отсутствующий фильтр по tenant'у — это Critical. `IConfiguration` в сервисе — это MINOR. Не сваливай их в один список без указания серьезности: интервьюер хочет видеть, что ты понимаешь разницу.
- Говори, когда не уверен: «Если этот id валидируется на gateway перед этим сервисом, то это Warning; я бы это проверил, а не полагался вслепую».
- Знай исключения: слабый хеш в тестовом хелпере — это не та же самая проблема, что и в production-коде.

### Практический пример

```csharp
[HttpPost("files/import")]
public async Task<IActionResult> Import([FromBody] ImportRequest request)
{
    try
    {
        _logger.LogInformation($"Import {request.Url} by {request.UserEmail}");
        var bytes = await _http.GetByteArrayAsync(request.Url);
        var path = Path.Combine("/data", request.WorkspaceId, request.FileName);
        await System.IO.File.WriteAllBytesAsync(path, bytes);
        if (request.Features.GetValue<bool>("IsAutoTranslateEnabled"))
            await _translator.StartAsync(request.WorkspaceId, path);
        return Ok();
    }
    catch (Exception ex) { return StatusCode(500, ex.ToString()); }
}
```

Сильный ответ в порядке приоритета:

| # | Находка | Правило | Серьезность |
|---|---|---|---|
| 1 | Нет `[Authorize]` на write endpoint'е | S20 / `missing-auth-endpoint` | Critical |
| 2 | `WorkspaceId` берется из тела запроса, не сравнивается с аутентифицированным workspace | S2 / `ownership-check` | Critical |
| 3 | `request.Url` запрашивается сервером без allow-листа, обработки редиректов и проверок IP | `ssrf-user-url` | Critical |
| 4 | `Path.Combine` с `WorkspaceId` и `FileName` из тела запроса | `path-traversal` / S9 | Critical |
| 5 | Feature flag берется из тела запроса | S1 | BLOCKER |
| 6 | `ex.ToString()` в ответе | `stack-trace-exposure` | Critical |
| 7 | Весь удаленный файл загружается в память, нет лимита размера, таймаута или `CancellationToken` | S22 | MAJOR |
| 8 | Email (PII) и URL в интерполированном сообщении лога | `pii-in-logs`, `log-injection` | Warning |

Совет: когда найдешь первый Critical, не останавливайся. Скажи «одно только это блокирует MR» и продолжай — обычно интервьюер закладывает несколько таких проблем.

---
## В Smartcat — краткая сводка специфики компании

- **Два скилла для ревью**: `security-smartcat-code-review` (чек-лист OWASP 2021, Critical/Warning/
  Suggestion, исключения, статус CI в JSON) и `review-security` (правила S1–S22 из реальных прошлых находок в
  `smartcat-ai-agents`, BLOCKER/MAJOR/MINOR). Фронтенд-аналог — `review-frontend-security`
  (FS1–FS11).
- **Идентификация тенанта** в `smartcat-ai-agents`: `src/Module.Mcp/Auth/PlatformUserContext.cs`, с
  fail-closed методом `GetRequiredWorkspaceId()`.
- **Серверные фиче-флаги**: `src/Module/Services/IFeatureService.cs`. Никогда не определяй доступ по
  `forwardedProps` / телу запроса.
- **Горячие зоны**, на которые указывает скилл для ревью: sidecar-прокси
  (`src/Module/Agents/PdfTranslation/SidecarHttpProxy.cs`), точка входа для фонового запуска, где
  делается слепок состояния HTTP-контекста, и middleware для клиентских инструментов.
- **Калибровка**: внутренние plain-HTTP API клиенты внутри кластера не считаются находками (findings); добавленный, а
  затем отключенный TLS — считается.
- **Исключения**: `test-workflows/**` пропускаются; тесты и миграции понижаются с Critical → Warning;
  examples/samples/mocks понижаются с Warning → Suggestion.
- **Прошлые инциденты**: читай `.claude-review/past-incidents.md` / `policies/past-incidents.yaml`, если в
  репозитории они есть, и ссылайся на оригинальный MR в описании находки.
- **Слои конфига**: секреты никогда не должны быть в закоммиченном конфиге; валидируй опции при запуске.

---
## Уголок собеседований

### Ты на месте кандидата

**1. Что такое IDOR и как предотвратить его в multi-tenant .NET-сервисе?**
Хороший ответ включает:
- Прямой доступ к объекту по id без проверки авторизации для этого объекта.
- Фильтрацию по тенанту в запросе, используя тенант из контекста авторизации, а не из самого запроса.
- Проверку владельца после получения данных, если источник не умеет фильтровать; предварительную scoped-проверку перед вызовом unscoped API.
- Выбор между 404 и 403; наличие теста с двумя тенантами.

**2. Почему GUID в качестве id — это не средство безопасности?**
Хороший ответ включает:
- Идентификаторы утекают (через URL, логи, шаринг, скриншоты); «сложно угадать» не значит «запрещено».
- Авторизация должна быть явной; GUID лишь усложняет перебор (enumeration).

**3. Как выглядит NoSQL-инъекция в MongoDB при использовании C#-драйвера?**
Хороший ответ включает:
- Склеенные из строк фильтры `BsonDocument.Parse`, `$where`, объекты-операторы из нетипизированного клиентского JSON, выбранные пользователем имена полей, неэкранированные регулярки.
- Решение: типизированные `Builders<T>`, типизированные DTO, вайтлист имён полей, `Regex.Escape` + якорь + ограничение длины.

**4. Что не так с `Path.Combine(root, userInput)`?**
Хороший ответ включает:
- Сегменты `..` позволяют выйти за пределы root-папки; если второй аргумент — абсолютный путь, root вообще отбрасывается.
- Нужно использовать `Path.GetFullPath` + `StartsWith(root + separator, Ordinal)`, или просто брать `Path.GetFileName`.
- Для URL: сначала декодируем, затем проверяем сегменты, затем кодируем обратно.

**5. Объясни, что такое SSRF, и как бы ты защитил фичу «импорт по URL».**
Хороший ответ включает:
- Сервер делает запросы к целям внутри сети, которые выбрал атакующий; пример с эндпоинтом метаданных.
- Вайтлисты, только https, отключение авто-редиректов, проверка отрезолвленного IP в момент подключения (защита от DNS rebinding), egress network policy, лимиты на размер ответа и timeout.

**6. PBKDF2, HKDF и SHA-256 — когда и что использовать?**
Хороший ответ включает:
- SHA-256: для отпечатков несекретных данных, но не для паролей или ключей, полученных из кодовых фраз.
- PBKDF2/Argon2id: для паролей с низкой энтропией, работают медленно + используют соль.
- HKDF: для деривации нескольких ключей из уже сильного ключа; параметр `info` разделяет их назначение.

**7. Почему нельзя генерировать токен для сброса пароля через `System.Random`?**
Хороший ответ включает:
- Это предсказуемый генератор; нужно использовать `RandomNumberGenerator.GetBytes(32)`; Base64URL кодирование; токен должен иметь срок жизни и быть одноразовым.

**8. Что должна содержать правильная конфигурация валидации JWT?**
Хороший ответ включает:
- Проверку issuer, audience, времени жизни и ключа подписи; разрешённые алгоритмы; clock skew.
- Метод `ReadJwtToken` ничего не валидирует; важно понимать разницу между Base64URL и Base64.

**9. Когда нужны antiforgery токены?**
Хороший ответ включает:
- При cookie-based аутентификации (когда браузер отправляет куки автоматически).
- Для bearer-токенов в заголовках они в таком виде не требуются; `SameSite` выступает как второй слой защиты.

**10. Почему `SetIsOriginAllowed(_ => true).AllowCredentials()` — это опасно, и почему CORS не является механизмом контроля доступа?**
Хороший ответ включает:
- Любой сайт сможет делать запросы с кредами (credentialed) от лица пользователя и читать ответы.
- CORS соблюдается только браузерами; при вызовах server-to-server он игнорируется.

**11. Как ты работаешь с секретами в ASP.NET Core сервисе?**
Хороший ответ включает:
- Инжект секретов платформой, типизированный `IOptions<T>`, `ValidateOnStart`, отсутствие секретов в Git и фронтенд-бандлах.
- При утечке — в первую очередь ротация; никогда их не логировать.

**12. Чего никогда не должно быть в логах, а что должно быть всегда?**
Хороший ответ включает:
- Никогда: токены, пароли, PII, содержимое документов, тела ответов на уровне Information.
- Всегда: security-ошибки, audit-события для критичных операций с указанием actor/tenant/target.

**13. Как защитить эндпоинт от слишком больших тел запросов?**
Хороший ответ включает:
- Использовать `RequestSizeLimit` / `IHttpMaxRequestBodySizeFeature` на уровне роута, возвращать 413, использовать стриминг вместо буферизации.
- Заголовок `ContentLength` может отсутствовать; память шарится между тенантами на поде.

**14. Что такое небезопасная десериализация в .NET?**
Хороший ответ включает:
- Когда `TypeNameHandling` не равен `None` при парсинге недоверенного JSON; использование `BinaryFormatter` (удален в .NET 9).
- Полиморфизм на основе вайтлистов через `[JsonDerivedType]` или кастомный binder.

**15. Как обеспечивать безопасность NuGet-зависимостей?**
Хороший ответ включает:
- Использовать NuGet Audit (транзитивный), ронять CI при высокой критичности, использовать lock-файлы, package source mapping, пинить точные версии, владеть и документировать используемые pre-release/fork версии.

### Ты на месте собеседующего

**О чём спрашивать.** Дай кандидату контроллер и сервис на 40–80 строк, где заложено 5–8 проблем из разных категорий (как в разобранном примере в 13.15). Попроси провести ревью «как если бы это был настоящий merge request», с оценкой критичности. Затем задай один вопрос по архитектуре: «Как бы ты построил изоляцию тенантов, чтобы новый разработчик не смог забыть про неё?»

**Вопросы для погружения:**

- «Ты сказал добавить фильтр по тенанту. Откуда берется id тенанта? Сможет ли фоновая джоба получить его?»
- «Что здесь лучше отдать: 403 или 404? Почему?»
- «Ты проверяешь хост URL по вайтлисту. После твоей проверки ответ DNS меняется. Что теперь?»
- «Почему `SHA256(password + salt)` — это по-прежнему плохой хэш для пароля?»
- «Парсинг JWT работает в твоих тестах. Почему он может падать у 1 из 4 реальных пользователей?» (из-за Base64URL)
- «Фича-флаг читается из тела запроса только для UI-подсказок. В какой момент это становится уязвимостью?»
- «Как бы ты протестировал, что ни один новый эндпоинт в будущем не будет добавлен без `[Authorize]`?»
- «На прошлой неделе у нас утёк API-ключ в commit. Какие наши шаги, по порядку?»

**Зелёные флаги:**

- Начинает с identity и тенанта, а не с нейминга.
- Обозначает критичность (severity) и последствия (impact) для каждой находки, отделяет блокеры от харденинга.
- Объясняет «почему» (сценарий атаки и последствия) в одном предложении, без излишней театральности и запугиваний эксплойтами.
- Предлагает структурное решение (fallback policy, репозиторий, который всегда добавляет тенант, именованный `HttpClient` для пользовательских URL, convention-тест), а не просто исправление конкретной строки.
- Спрашивает про контекст, вместо того чтобы делать допущения: «А есть ли перед этим проверка на гейтвее?»

**Красные флаги:**

- Перечисляет только проблемы со стилем или предлагает только «добавить try/catch».
- «Это внутренний сервис, поэтому он в безопасности» или «GUID невозможно угадать».
- Чинит инъекцию ручным экранированием строк вместо использования типизированных билдеров.
- Хэширует пароли через SHA-256 или шифрует ключом, полученным из `SHA256(passphrase)`.
- Предлагает `AllowAnyOrigin` или `DangerousAcceptAnyServerCertificateValidator` в стиле «ну пока пусть будет так».
- Логирует токен «чтобы отладить проблему с авторизацией».

**Критерии оценки:**

| Уровень | Сигналы |
|---|---|
| Junior | Находит stack trace и захардкоженный секрет; знает про «SQL-инъекцию»; не имеет модели оценки критичности (severity) |
| Senior | Находит IDOR/проблемы тенанта, инъекции, SSRF и path traversal; предлагает корректные решения через типизированные API; оценивает критичность; добавляет негативные тесты |
| Staff | Всё, что умеет Senior, плюс: структурное предотвращение (дефолтные настройки, конвенции, тесты, которые падают на новом коде), составление threat model на границах доверия, понимание DNS rebinding и TOCTOU, процессы ротации ключей и шаги при инцидентах, честная калибровка false positives |
## Упражнения

1. **Найди утечку tenant.** В репозитории есть `UpdateStatusAsync(Guid taskId, Status status)`, который вызывает `UpdateOneAsync(x => x.Id == taskId, ...)`. Перепиши его так, чтобы он был безопасным, и напиши тест, который поймал бы этот баг.
2. **Безопасный поиск.** Напиши фильтр MongoDB для строки поиска «имя проекта начинается с». Требования: регистронезависимый, ограничен рамками tenant, безопасный от regex-инъекций и ReDoS.
3. **Исправь путь в sidecar.** Прокси собирает строку `"/" + conversationId + "/" + Uri.UnescapeDataString(file)`. Перечисли все проблемы (как минимум три) и напиши исправленную версию.
4. **Ревью генерации ключей.** Коллега шифрует учетные данные клиентов с помощью `Aes.Create()` и `Key = SHA256.HashData(Encoding.UTF8.GetBytes(_options.Passphrase))`, с фиксированным IV. Напиши комментарий к code-review и предложи безопасную архитектуру.
5. **Дизайн защиты от SSRF.** Спроектируй фичу вебхуков, где клиенты регистрируют URL, а сервис вызывает его при наступлении событий. Что ты будешь валидировать при регистрации, во время вызова и на сетевом уровне?
6. **Модель угроз.** Прогони STRIDE для «инструмента AI-агента, который читает файл из Drive по id и отправляет его текст в LLM». Назови три главных риска и меры защиты от них.

<details>
<summary>Ответы</summary>

1. Добавь tenant в фильтр:
   `Builders<TaskItem>.Filter.Eq(x => x.AccountId, accountId) & Builders<TaskItem>.Filter.Eq(x => x.Id, taskId)`,
   беря `accountId` из контекста пользователя (или передавая явно от доверенного вызывающего кода в background job). Проверь `MatchedCount == 0` → не найдено. Тест: создай задачу для аккаунта B, выполни действие от лица аккаунта A, проверь, что ничего не найдено **и** что сохраненный статус не изменился.

2. Ограничение длины (например, 100), `"^" + Regex.Escape(input)`, `BsonRegularExpression(pattern, "i")`,
   в комбинации с `Eq(AccountId)`. Упомяни, что case-insensitive regex не может эффективно использовать обычный индекс; нормализованное поле в нижнем регистре с префиксным regex или collation-индекс работают лучше на больших объемах.

3. Проблемы: в пути нет tenant/workspace (S3); декодирование **после** конкатенации означает, что `%2e%2e` или
   `%2f` превратятся в `..` или `/` — path traversal (S9); нет валидации сегментов; нет повторного кодирования. Исправление: собирай путь из `workspaceId`, `conversationId`, `fileName`; для каждого из них сделай decode (если приходит в закодированном виде), отклони `.`,
   `..`, пустые строки, `/`, `\`, затем используй `Uri.EscapeDataString` и склей.

4. Комментарий: S16 MAJOR — быстрый хэш без соли в качестве KDF; фиксированный IV в режиме CBC сливает одинаковые открытые тексты и не обеспечивает целостность. Замена: случайный master-ключ из хранилища секретов (а не парольная фраза), HKDF для каждой цели, `AesGcm` со случайным 12-байтным nonce на каждое сообщение, хранить `{keyId, nonce, tag, ciphertext}`,
   валидация опций при старте (S17), задокументированная ротация. Если парольной фразы не избежать, используй PBKDF2 с уникальной солью на каждый ключ и большим числом итераций.

5. Регистрация: парсинг через `Uri`, только https, отклонять IP-адреса в приватных диапазонах и данные пользователя (user info),
   опционально проверять владение (challenge). Во время вызова: именованный `HttpClient` с проверкой IP в `ConnectCallback`, `AllowAutoRedirect = false`, короткие timeout, ограничение размера ответа, подписывание payload через HMAC, чтобы получатель мог его верифицировать. Сеть: egress-политика, блокирующая внутренние диапазоны и metadata endpoint для этого workload.

6. Пример: (I) кросс-tenant чтение — id файла не проверяется на принадлежность к workspace → проверка владения после извлечения (S2); (T/E) prompt-инъекция в тексте файла заставляет агента вызывать другие инструменты (tools) →
   относись к тексту файла как к данным, ограничь доступы для tool, требуй подтверждения для записи; (I) PII/текст документа в логах или трейсах → логируй только id (S11). Также D: очень большие файлы → ограничение размера перед отправкой.

</details>

---

## Итоги

- Изоляция tenant — риск номер один в multi-tenant SaaS: фильтруй по tenant из аутентифицированного контекста, проверяй принадлежность и тестируй с двумя tenant.
- Идентичность берется из principal, никогда из тела запроса — это касается и id акторов, и feature flags.
- Инъекция — это когда данные становятся структурой: используй типизированные билдеры MongoDB, `ArgumentList`, поля из allow-list, экранированные и заякоренные regex, и никогда не используй `$where` или `TypeNameHandling` на не доверенном вводе.
- `Path.Combine` отбрасывает корень для абсолютных путей; резолви через `GetFullPath` и проверяй префикс; для URL сначала делай decode, затем валидируй сегменты, и только потом делай re-encode.
- SSRF требует эшелонированной защиты: allow-list, никакого auto-redirect, проверка IP во время коннекта, egress-правила.
- Подходящая криптография для каждой задачи: PBKDF2/Argon2id для паролей, HKDF для сильных ключей, `AesGcm` для шифрования, `RandomNumberGenerator` для токенов, и никогда не отключай валидацию TLS.
- Полностью валидируй JWT (issuer, audience, lifetime, key, алгоритмы); части JWT — это Base64URL.
- Никогда не возвращай stack traces; используй ProblemDetails с trace id. Ограничивай размер тела запроса и используй stream.
- Секреты: должны инжектиться платформой, типизированные `IOptions<T>`, `ValidateOnStart`, при утечке сначала делай ротацию.
- На ревью следуй фиксированному порядку (идентичность, tenant, ввод, вывод, секреты, логи, ресурсы) и давай каждой находке severity и вариант исправления.

Колода Anki: anki/13-security.txt
