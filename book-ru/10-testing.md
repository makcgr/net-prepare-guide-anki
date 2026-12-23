<!-- src-sha256: 8068cf4e07f4 -->
# 10. Юнит- и интеграционное тестирование: NUnit, FakeItEasy, AAA

## Почему эта глава важна

Почти на каждом .NET-собеседовании есть блок про тестирование. Иногда вопросы задают в лоб («как ты будешь тестировать этот
сервис?»), иногда они спрятаны внутри live-coding задачи («а теперь напиши для этого тест»). Собеседующий
многое из этого понимает: знаешь ли ты, где тесту самое место, что мокать, а что оставлять настоящим, и как
сделать время, рандом и concurrency детерминированными. В реальной работе именно тесты позволяют тебе без страха менять
десятилетний монолит. В Smartcat тесты — это еще и merge gate: багфикс без теста, который
падает без этого фикса, обычно не проходит ревью.

## Чему ты научишься

- Выбирать правильный уровень для теста (unit, Mongo, component, end-to-end) и объяснять цену каждого из них.
- Писать тесты на NUnit, используя constraint model, параметризованные кейсы, правильный жизненный цикл и безопасное параллельное выполнение.
- Использовать FakeItEasy для сетапа, возврата значений (returns), исключений (throws), матчинга аргументов, верификации и перехвата аргументов, а также понимать, когда фейки вообще не нужны.
- Делать время, ID, асинхронный код и concurrency детерминированными в тестах.
- Запускать из CLI ровно те тесты, которые тебе нужны, и избегать ловушки «фильтр был молча проигнорирован».
- Ревьюить тестовые MR по четкому чек-листу и объяснять каждую находку.

---

## 1. Пирамида тестирования и что где тестировать

Пирамида — идея старая, но ее суть по-прежнему верна: **тест стоит времени на его запуск и
времени на то, чтобы разобраться, почему он упал**. Быстрые, сфокусированные тесты должны составлять большинство. Медленных, широких тестов должно
быть мало, и они должны проверять связки (wiring), которые мелкие тесты не видят.

```mermaid
flowchart TB
    E2E["End-to-end / UI (Playwright)<br/>few, slow, cover user flows"]
    COMP["Component / integration<br/>(TestServer + real Mongo)<br/>HTTP contract, DI wiring, queries"]
    DB["Repository tests<br/>(ephemeral or Docker Mongo)<br/>queries, indexes, schema shapes"]
    UNIT["Unit tests (BaseTest + FakeItEasy)<br/>many, fast, one behaviour each"]
    E2E --> COMP --> DB --> UNIT
```

| Уровень | Что он доказывает | Чего он доказать не может | Обычная цена |
|---|---|---|---|
| Unit | Бизнес-правила, ветвления, обработку ошибок одного класса | Что DI-обвязка, сериализация или запросы работают | Миллисекунды |
| Repository (Mongo) | Фильтры, проекции, индексы, старые форматы документов | HTTP-контракт, авторизацию | Десятки и сотни мс на тест |
| Component (in-process host) | Роутинг эндпоинтов, model binding, DI-граф, middleware, настоящую Mongo | Другие реальные сервисы, реальный брокер Kafka | Секунды на старт хоста, затем быстро |
| End-to-end | Пользовательский флоу через все сервисы | Почему он упал (место падения далеко от причины) | Минуты, нестабильны (flaky) по своей природе |

**Что и где тестировать (эмпирические правила):**

- Вычисления, переходы стейт-машины, правила валидации → unit-тест.
- Фильтр Mongo, особенно с полями `null` / missing / `0` → repository-тест на реальной Mongo.
  Фейковый репозиторий ничего не доказывает о самом запросе.
- Новый эндпоинт → component-тест, который дергает его по HTTP прямо внутри процесса теста.
- Баг, пофикшенный в проде → регрессионный тест на **самом низком уровне, который может его воспроизвести**.

**Частая ошибка:** тестировать запрос в Mongo, подсовывая фейковый `IMongoCollection<T>`. В итоге ты тестируешь то, что твой код
вызывает драйвер, а не то, что запрос возвращает правильные документы. API драйвера огромный, и сетап фейка
превращается в копию реализации.

**Совет:** когда сомневаешься в выборе уровня, спроси себя: «что сломается, если этот тест написан неверно?» Если
ответ — «запрос к SQL/Mongo», то тест обязан ходить в настоящую базу.

---
## 2. Основы NUnit

NUnit — это дефолтный тестовый фреймворк в бэкенд-репозиториях Smartcat (monolith, PTS, WOS, FDA, Scol). Некоторые новые сервисы (например, `smartcat-ai-agents`) используют xUnit, поэтому на собеседованиях можно встретить и то, и другое.

### 2.1 Атрибуты и жизненный цикл

```csharp
[TestFixture]
public class InvoiceCalculatorTests
{
    private InvoiceCalculator _calculator = null!;

    [OneTimeSetUp]    // once, before all tests of the fixture
    public void StartExpensiveThings() { }

    [SetUp]           // before EACH test
    public void CreateCalculator() => _calculator = new InvoiceCalculator();

    [TearDown]        // after EACH test, also after a failed test
    public void Cleanup() { }

    [OneTimeTearDown] // once, after all tests of the fixture
    public void StopExpensiveThings() { }

    [Test]
    public void Should_return_zero_when_there_are_no_lines()
    {
        // Arrange
        var lines = Array.Empty<InvoiceLine>();

        // Act
        var total = _calculator.Total(lines);

        // Assert
        Assert.That(total, Is.EqualTo(0m));
    }
}
```

Также существует `[SetUpFixture]` для класса вне любой фикстуры: его `[OneTimeSetUp]` выполняется один раз для всего неймспейса (или для всей сборки, если у класса нет неймспейса).

**В Smartcat:** В PTS есть `src/Tests/GlobalSetup.cs` — это `[SetUpFixture]`, который один раз регистрирует конвенции Mongo и увеличивает минимальный размер thread-pool, потому что каждая компонентная фикстура поднимает полноценный хост, а NUnit блокирует поток на каждый асинхронный тест.

**Важное отличие от xUnit:** NUnit создает **один инстанс класса фикстуры для всех его тестов** (по умолчанию). xUnit создает новый инстанс на каждый тест. В NUnit поле, которое ты задаешь в одном тесте, останется и в следующем, если только `[SetUp]` его не сбросит. В NUnit 3.13+ это можно переключить с помощью `[FixtureLifeCycle(LifeCycle.InstancePerTestCase)]`.

**Частая ошибка:** инициализировать поле при его объявлении (`private readonly List<int> _items = new();`) и мутировать его в тестах. Поскольку инстанс общий, второй тест увидит данные первого теста.

### 2.2 Параметризованные тесты: `TestCase` и `TestCaseSource`

```csharp
[TestCase(0, ExpectedResult = "Zero")]
[TestCase(1, ExpectedResult = "One")]
public string Should_return_word_when_given_number(int number) => _converter.ToWord(number);

[TestCase("", false)]
[TestCase(null, false)]
[TestCase("valid@email.com", true)]
public void Should_validate_email(string? email, bool expected)
{
    var result = _validator.IsValidEmail(email);

    Assert.That(result, Is.EqualTo(expected));
}
```

`TestCase` принимает только константы времени компиляции. Для сложных входных данных (словарей, рекордов, объектов) используй `TestCaseSource`, указывающий на **статический** член:

```csharp
[TestCaseSource(nameof(StatusCases))]
public void Should_calculate_task_status(ScopeStatus[] scopes, ProjectTaskStatus expected)
{
    var status = _calculator.Calculate(scopes);

    Assert.That(status, Is.EqualTo(expected));
}

private static IEnumerable<TestCaseData> StatusCases()
{
    yield return new TestCaseData(new[] { ScopeStatus.Completed }, ProjectTaskStatus.Completed)
        .SetName("Should_complete_task_when_all_scopes_are_completed");
    yield return new TestCaseData(Array.Empty<ScopeStatus>(), ProjectTaskStatus.Created)
        .SetName("Should_keep_task_created_when_there_are_no_scopes");
}
```

**В Smartcat:** `project-tasks-service/src/Tests/Services/ProjectTaskStateCalculatorTests.cs` — хороший реальный пример: один калькулятор, множество таблиц `TestCaseSource` с assignments, invitations и статистикой по scope, а также короткое тело теста, которое вызывает `Calculate` и проверяет состояние.

**Совет:** `SetName` (или `TestName = "..."` в `TestCase`) дает каждой строке читаемое имя в отчете о тестах. Без этого ты увидишь `Should_calculate_task_status(System.Int32[],Created)`.

### 2.3 Категории, `Assume`, `Assert.Multiple`

```csharp
[Test, Category("Integration")]
public async Task Should_find_documents_by_account() { /* ... */ }
```

- `[Category("Integration")]` позволяет исключить медленные тесты: `-- --filter "TestCategory!=Integration"`.
- `Assume.That(...)` помечает тест как **inconclusive** (безрезультатный, а не упавший), если предварительное условие ложно. Используй это для preconditions на этапе Arrange, а не для результатов.
- `Assert.Multiple(() => { ... })` репортит все упавшие ассерты в блоке, а не только первый. Полезно, когда один результат описывается несколькими полями.

### 2.4 Параллельное выполнение

По умолчанию NUnit запускает тесты **последовательно**. Параллелизм нужно включать явно:

```csharp
[TestFixture, Parallelizable(ParallelScope.Fixtures)] // this fixture can run next to other fixtures
public class TeamInvitationTests : BaseComponentTest { }

[TestFixture, Parallelizable(ParallelScope.All)]      // its tests can also run in parallel with each other
public class PureCalculatorTests { }
```

`[assembly: LevelOfParallelism(4)]` задает количество потоков-воркеров.

Опасность кроется в shared state. `ParallelScope.All` вместе с дефолтным «один инстанс фикстуры» означает, что два теста будут писать в одни и те же поля одновременно. Используй `ParallelScope.All` только для фикстур без мутабельных полей или вместе с `[FixtureLifeCycle(LifeCycle.InstancePerTestCase)]`.

**В Smartcat:** Компонентные фикстуры PTS используют `Parallelizable(ParallelScope.Fixtures)`: фикстуры выполняются параллельно, а тесты внутри одной фикстуры идут друг за другом на одном поднятом хосте.

**Частая ошибка:** параллельные фикстуры, которые шарят одно имя базы данных Mongo или один статический кеш. Каждой параллельной фикстуре нужна своя база данных (или уникальные ID на каждый тест).

---
## 3. Утверждения (assertions): только constraint model

В NUnit есть два стиля утверждений. **Классический** стиль (`Assert.AreEqual(expected, actual)`) и
**constraint** стиль (`Assert.That(actual, Is.EqualTo(expected))`). В NUnit 4 классический стиль перенесли в
`ClassicAssert` в пространстве имен `NUnit.Framework.Legacy`.

**В Smartcat (правило PTS):** утверждения используют только constraint model. Классические ассерты (`Assert.AreEqual`,
`CollectionAssert.*`, `ClassicAssert.*`) отклоняются анализаторами, и из-за
`TreatWarningsAsErrors` они **роняют билд**. Считай constraint model дефолтом в любом
репозитории Smartcat.

Почему constraint model лучше:
- Порядок аргументов всегда начинается с `actual`; ты не перепутаешь местами "expected" и "actual" по ошибке.
- Ограничения (constraints) комбинируются: `Is.Not.Null.And.Not.Empty`, `Has.Count.EqualTo(3)`.
- Сообщения об ошибках понятнее, особенно для коллекций.

| Классика (не используй) | Constraint model |
|---|---|
| `Assert.AreEqual(5, x)` | `Assert.That(x, Is.EqualTo(5))` |
| `Assert.IsTrue(ok)` | `Assert.That(ok, Is.True)` |
| `Assert.IsNull(r)` | `Assert.That(r, Is.Null)` |
| `CollectionAssert.AreEquivalent(a, b)` | `Assert.That(b, Is.EquivalentTo(a))` |
| `CollectionAssert.Contains(list, x)` | `Assert.That(list, Does.Contain(x))` |
| `StringAssert.StartsWith("Err", s)` | `Assert.That(s, Does.StartWith("Err"))` |
| `Assert.Greater(x, 0)` | `Assert.That(x, Is.GreaterThan(0))` |

Еще несколько полезных constraints:

```csharp
Assert.That(list, Is.Empty);
Assert.That(list, Has.Count.EqualTo(3));
Assert.That(list, Has.All.Matches<Item>(i => i.IsValid));
Assert.That(list, Is.Ordered.By(nameof(Item.CreatedAt)));
Assert.That(name, Is.EqualTo("TEST").IgnoreCase);
Assert.That(value, Is.InRange(1, 100));
Assert.That(when, Is.EqualTo(expected).Within(TimeSpan.FromSeconds(1)));
```

### 3.1 Исключения и async

```csharp
// Sync
var ex = Assert.Throws<ArgumentException>(() => service.Process(null!));
Assert.That(ex!.ParamName, Is.EqualTo("input"));

// Async: the delegate is a Func<Task>
Func<Task> act = () => service.ProcessAsync(request, CancellationToken.None);
var error = Assert.ThrowsAsync<InvalidOperationException>(act);
Assert.That(error!.Message, Does.Contain("already completed"));
```

Факты, которые всплывают на собеседованиях и ревью:

- `Throws<T>` / `ThrowsAsync<T>` проверяют на **точное** совпадение типа. Исключение `TaskCanceledException` не удовлетворит
  `ThrowsAsync<OperationCanceledException>`. Используй `Assert.CatchAsync<T>` или
  `Assert.That(act, Throws.InstanceOf<T>())`, если подходит подтип.
- Никогда не пиши `async void` тесты. NUnit не может отследить их результат; ошибки могут потеряться.
- `Assert.ThrowsAsync` блокирует поток до завершения таски, поэтому он возвращает исключение напрямую; тебе не
  нужно делать для него `await`.

**В Smartcat (правила ревью в монолите, из практики ревью):**
- `AsyncTestDelegate` помечен как obsolete в версии NUnit монолита, а ворнинг CS0618 считается ошибкой. Объявляй
  `Func<Task> act = ...` и передавай его в `Assert.ThrowsAsync<T>(act)`.
- Шаг Act — это вызов с `await`. Использовать `Assert.DoesNotThrowAsync(() => sut.Run())` как единственную проверку — это
  слабый тест; ревьюеры попросят добавить реальную проверку (сохраненный стейт, вызов, которого не должно было быть).

---

## 4. FakeItEasy

FakeItEasy — это mock-библиотека в бэкенд-репозиториях Smartcat. Все начинается с `A.Fake<T>()` и
`A.CallTo(...)`.

### 4.1 Создание и настройка

```csharp
var repository = A.Fake<IDocumentRepository>();

A.CallTo(() => repository.GetById(documentId)).Returns(document);           // exact argument
A.CallTo(() => repository.GetById(A<Guid>._)).Returns(document);            // any argument
A.CallTo(() => repository.GetById(A<Guid>._)).Returns((Document?)null);     // explicit null
A.CallTo(() => repository.GetNext()).ReturnsNextFromSequence(first, second);
A.CallTo(() => clock.UtcNow()).ReturnsLazily(() => current);                // computed per call
```

Для асинхронных методов в FakeItEasy есть перегрузки, которые принимают результат напрямую:

```csharp
// Task<Document> GetByIdAsync(Guid id, CancellationToken ct)
A.CallTo(() => repository.GetByIdAsync(id, A<CancellationToken>._)).Returns(document);
A.CallTo(() => repository.SaveAsync(A<Document>._, A<CancellationToken>._))
    .ThrowsAsync(new TimeoutException());
```

**Что возвращает ненастроенный fake** (классический вопрос на собеседовании): фейки в FakeItEasy по умолчанию "loose" (свободные).
Ненастроенный вызов возвращает **dummy**-значение (заглушку): `0`/`false` для value-типов, `""` для `string`, пустой
завершенный `Task`, `Task<T>` с dummy `T`, и **еще один fake** для интерфейса, который можно замокать. Он
**не** возвращает `null` для интерфейса. Поэтому "репозиторий ничего не нашел" нужно настраивать
явно с помощью `.Returns((Document?)null)`.

**Частая ошибка:** тест на ветку "not found", где забыли прописать явный `null`. Fake вернет
dummy-документ, код пойдет по happy path, и тест проверит не то, что нужно (или пройдет чисто случайно).

Strict фейки (строгие) падают при любом ненастроенном вызове:

```csharp
var api = A.Fake<IPaymentApi>(options => options.Strict());
```

Используй их редко. Из-за них тесты ломаются при каждом безобидном рефакторинге.

### 4.2 Throws

```csharp
A.CallTo(() => repository.Save(A<Entity>._))
    .Throws(new InvalidOperationException("Database error"));

A.CallTo(() => repository.GetById(A<Guid>.That.Matches(id => id == Guid.Empty)))
    .Throws<ArgumentException>();
```

### 4.3 Матчинг аргументов

```csharp
A<Entity>._                                        // any value (same as A<Entity>.Ignored)
A<Entity>.That.Matches(e => e.Name == "Test")      // condition
A<string>.That.StartsWith("SUPPORT-")              // built-in helpers
A<IEnumerable<Guid>>.That.IsSameSequenceAs(ids)    // sequence equality
```

### 4.4 Верификация

```csharp
A.CallTo(() => repository.Save(A<Entity>._)).MustHaveHappenedOnceExactly();
A.CallTo(() => repository.Save(A<Entity>._)).MustHaveHappened(3, Times.Exactly);
A.CallTo(() => repository.Delete(A<Guid>._)).MustNotHaveHappened();

// Order between calls
A.CallTo(() => lockService.Take(id)).MustHaveHappened()
    .Then(A.CallTo(() => repository.Save(A<Entity>._)).MustHaveHappened());
```

### 4.5 Захват аргументов

```csharp
var saved = new List<Entity>();
A.CallTo(() => repository.Save(A<Entity>._))
    .Invokes((Entity e) => saved.Add(e))
    .Returns(Task.CompletedTask);

await service.ProcessAll();

Assert.That(saved, Has.Count.EqualTo(3));
Assert.That(saved, Has.All.Matches<Entity>(e => e.Status == EntityStatus.Processed));
```

В новых версиях FakeItEasy (8+) для этой же цели появился `A.Captured<T>()`.

### 4.6 Проверяй стейт, а не только вызовы

Правило **T5** в `review-tests-backend` подсвечивает тесты, которые проверяют только *как часто* вызывался fake. Утверждение
на количество вызовов привязывается к реализации: валидный рефакторинг (например, объединение двух сохранений в одно) сломает
тест, хотя поведение останется прежним.

```csharp
// BAD: only says "Update was called twice"
A.CallTo(() => repo.Update(A<ProjectTask>._, A<Action<ProjectTask>>._, A<CancellationToken>._))
    .MustHaveHappened(2, Times.Exactly);

// BETTER: also checks the observable result
Assert.That(task1.DeadlineTime, Is.EqualTo(deadline));
Assert.That(task2.DeadlineTime, Is.EqualTo(deadline));
```

Верификация вызова уместна, когда сам вызов **является** ожидаемым поведением: "событие должно быть опубликовано",
"внешний API не должен вызываться, если выключен фиче-флаг".

---
## 5. `BaseTest` и базовые классы тестов в Smartcat

**В Smartcat:** тесты наследуются от базовых классов в общих утилитах для тестирования (например, `Smartcat.TestUtils.Mocks` в PTS, `Smartcat.Tests.Common` в монолите).

| Базовый класс | Применение | Особенности |
|---|---|---|
| `BaseTest` | Юнит-тесты с фейками | Небольшой DI-контейнер, хелперы FakeItEasy, без БД |
| `BaseEphemeralMongoTest` | Быстрые тесты с БД | Mongo in-process, без Docker |
| `BaseMongoTest` | Интеграционные тесты | Mongo в Docker, персистентная |
| `BaseKafkaTest` | Обмен сообщениями | Kafka в Docker |
| `BaseElasticsearchTest` | Поиск | Elasticsearch в Docker |

`BaseTest` дает тебе контейнер на каждый тест:

```csharp
[TestFixture]
public class DocumentServiceTests : BaseTest
{
    private IDocumentRepository _repository = null!;

    [SetUp]
    public void Setup()
    {
        _repository = AddFake<IDocumentRepository>();
        AddSingleton<IDocumentService, DocumentService>();
    }

    [Test]
    public void Should_return_null_when_document_is_not_found()
    {
        // Arrange
        var id = Guid.NewGuid();
        A.CallTo(() => _repository.GetById(id)).Returns((Document?)null);
        var service = Get<IDocumentService>();

        // Act
        var result = service.TryGet(id);

        // Assert
        Assert.That(result, Is.Null);
    }
}
```

- `AddFake<T>()` регистрирует фейк и возвращает его (опционально принимает лямбду для настройки).
- `AddSingleton<TService, TImpl>()` регистрирует реальную реализацию.
- `Get<T>()` резолвит тестируемый класс с уже внедренными зависимостями.

Реальный пример из PTS (`src/Tests/Managers/ProjectTaskDeadlineManagerTests.cs`) показывает, что вызов `Get<T>()` для незарегистрированного интерфейса возвращает фейк, который можно настроить. Скорее всего, это фича авто-фейков базового класса (вывод сделан из кода; проверь базовый класс, прежде чем полагаться на это):

```csharp
[SetUp]
public void SetUp()
{
    var provider = Get<IDateTimeProvider>();
    A.CallTo(() => provider.UtcNow()).Returns(_deadlineTime);
    AddSingleton<IDateTimeProvider>(provider);
}

[Test]
public async Task Should_update_deadline_for_all_tasks_from_request()
{
    // Arrange
    var projectTaskRepository = Get<IProjectTaskRepository>();
    var task1 = createProjectTask(_projectTaskId1, "TR-1");
    var task2 = createProjectTask(_projectTaskId2, "TR-2");
    var taskIds = new HashSet<Guid> { task1.Id, task2.Id };
    A.CallTo(() => projectTaskRepository.GetByCriteria(
            A<ProjectTaskSelectionCriteria>.That.Matches(c => taskIds.SetEquals(c.ProjectTaskIds))))
        .Returns(new[] { task1, task2 });
    var manager = Get<ProjectTaskDeadlineManager>();
    var request = createRequest(taskIds);

    // Act
    await manager.ChangeProjectTaskDeadlines(request, CancellationToken.None);

    // Assert
    Assert.That(task1.DeadlineTime, Is.EqualTo(_deadlineTime));
    Assert.That(task2.DeadlineTime, Is.EqualTo(_deadlineTime));
}
```

**Зачем нужен контейнер в юнит-тестах?** Тестируемый класс получает зависимости конструктора из DI.
Когда добавляется новая зависимость, тесты, которым она не важна, продолжают компилироваться и работать, потому что контейнер подставляет фейк. С вызовом `new DocumentService(a, b, c)` в каждом тесте один новый параметр конструктора ломает полсотни тестов. Компромисс в том, что связывание становится менее прозрачным. Для крошечных чистых классов `new Calculator()` всё еще остается самым понятным выбором.

---

## 6. Нейминг, AAA и одно поведение на тест

### 6.1 Нейминг: `Should_<behaviour>_when_<condition>`

**В Smartcat:** конвенция — это `Should_do_something[_when_condition]`, подчеркивания, нижний регистр после `Should`.

```csharp
[Test] public void Should_return_empty_list_when_no_documents() { }
[Test] public void Should_throw_when_name_is_empty() { }
[Test] public void Should_increment_retry_count_when_processing_fails() { }
[Test] public void Should_not_call_handler_when_filter_rejects() { }
```

Имя — это спецификация. Когда тест падает в CI, одно только имя должно говорить тебе, какое правило сломалось.
`Test1`, `ProcessTest` или `Should_work` ни о чем не говорят (правило **T7**).

Примечание: общий скилл `review-tests-backend` приводит `MethodName_Scenario_ExpectedOutcome` в качестве примера. Этот пример взят из репозитория с xUnit. В репозиториях с NUnit (монолит, PTS, WOS, FDA) следуй конвенции `Should_..._when_...`. На собеседовании суть остается той же: **имя описывает поведение и условие**, а точный формат — это выбор команды.

### 6.2 Строгий AAA

```csharp
[Test]
public async Task Should_process_document_when_input_is_valid()
{
    // Arrange
    var document = new Document { Id = Guid.NewGuid(), Name = "Test" };
    var repository = AddFake<IDocumentRepository>();
    A.CallTo(() => repository.GetById(document.Id)).Returns(document);
    var service = Get<DocumentService>();

    // Act
    var result = await service.Process(document.Id);

    // Assert
    Assert.That(result.IsSuccess, Is.True);
}
```

Правила:
- Маркеры `// Arrange`, `// Act`, `// Assert` с пустыми строками между частями.
- **Чистые маркеры.** В монолите `// Arrange: a fresh stage` — это повод для придирки на код-ревью. Выноси объяснение в имя теста.
- **Один Act на тест.** Если тебе нужно два Act, значит у тебя два поведения, или ты тестируешь последовательность (тогда так и назови ее — как последовательность).
- **Предусловия идут в Arrange** в виде `Assume.That`, а не как `Assert.That` после Act. Assert после Act читается так, будто это и есть результат.
- Когда Act и Assert невозможно разделить (например, при проверке исключения), `// Act & Assert` вполне допустим. Ты увидишь это в компонентных тестах PTS для многошаговых сценариев.

### 6.3 Одно поведение на тест

```csharp
// BAD: four behaviours; a failure in "Create" hides the other three
[Test]
public void Should_handle_all_crud_operations()
{
    var entity = service.Create(data);
    entity.Name = "Updated";
    service.Update(entity);
    service.Delete(entity.Id);
    Assert.That(service.GetById(entity.Id), Is.Null);
}

// GOOD
[Test] public void Should_create_entity_when_data_is_valid() { }
[Test] public void Should_update_entity_name() { }
[Test] public void Should_delete_entity_by_id() { }
```

«Одно поведение» — это не «один `Assert.That`». Несколько ассертов, которые описывают **один** результат (статус, action point, флаги одного объекта состояния) — это нормально; группируй их с помощью `Assert.Multiple`.

### 6.4 Никакого разделяемого изменяемого состояния

```csharp
// BAD: static state leaks across tests and across parallel fixtures
private static Entity _sharedEntity = new Entity();

// GOOD: fresh state per test
[SetUp]
public void Setup() => _entity = new Entity();
```

Зависимость от порядка выполнения — это симптом: тест проходит по отдельности и падает при полном прогоне (или наоборот). По умолчанию NUnit выполняет тесты внутри фикстуры в алфавитном порядке, но **никогда не полагайся на это**.

---
## 7. Используй mock только на швах (seams)

**В Smartcat (правило PTS):** делай mock только на **швах**: внешние сервисы, время, случайность, I/O. Никогда не делай mock тестируемого типа или простых value objects. Предпочитай реальную связку там, где это дешево (ephemeral Mongo вместо написанного вручную fake).

**Шов** (seam) — это место, где можно заменить поведение без редактирования тестируемого кода, обычно это внедренный интерфейс на границе твоего процесса.

| Делай fake | Оставляй реальным |
|---|---|
| HTTP-клиенты к другим сервисам (`ISmartcatApiClient`, `IScolApiClient`) | Тестируемый класс |
| Время (`TimeProvider`, `IDateTimeProvider`) | Value objects, DTO, records |
| Случайные числа, генерация ID (когда значение важно) | Чистые helper'ы и mapper'ы |
| Публикация сообщений (Kafka producer, outbox writer) на уровне unit-тестов | Mongo, в тестах репозитория |
| Клиент feature flags | Интерфейсы, добавленные в том же MR, если реальный класс дешевый |

Правило **T6** (MAJOR): тест для класса `X`, который делает fake интерфейса `IY`, добавленного **в том же MR**. Оба новые, поэтому fake лишь повторяет то, что, по мнению автора, делает `IY`. Реальное взаимодействие при этом никогда не тестируется. Используй реальный `Y` или добавь интеграционный тест.

Для чего еще не нужно делать fake:
- `ILogger` для assert'ов по сообщениям (правило **T10**, NIT). Текст лога — это не контракт.
- `IMongoCollection<T>` (смотри раздел 1).
- Сам `HttpClient`. Если тебе нужно сделать fake для HTTP, сделай fake `HttpMessageHandler` или, еще лучше, типизированного интерфейса API-клиента.

**Частая ошибка:** «делать mock всего, чтобы тест был unit-тестом». Результат — тест проходит, в то время как production падает, потому что каждое интересное взаимодействие было заменено предположением автора.

---

## 8. Тесты MongoDB

### 8.1 Ephemeral против Docker

```csharp
[TestFixture]
public class DocumentRepositoryTests : BaseEphemeralMongoTest
{
    private DocumentRepository _repository = null!;

    [SetUp]
    public void Setup() => _repository = new DocumentRepository(CreateDatabase()); // fresh DB per test

    [Test]
    public async Task Should_save_and_retrieve_document()
    {
        // Arrange
        var document = new Document { Id = Guid.NewGuid(), Name = "Test" };

        // Act
        await _repository.Save(document);

        // Assert
        var stored = await _repository.GetById(document.Id);
        Assert.That(stored?.Name, Is.EqualTo("Test"));
    }
}
```

| | `BaseEphemeralMongoTest` | `BaseMongoTest` / Docker fixtures |
|---|---|---|
| Нужен Docker | Нет | Да (или существующая Mongo через переменную окружения) |
| Скорость | Быстро | Более медленный запуск |
| Фичи | Базовый CRUD, запросы | Реальный сервер: replica set, транзакции, индексы |
| Использовать для | Логика репозитория | Транзакции, создание индексов, тесты миграций |

**В Smartcat (PTS):**
- PTS использует транзакции, поэтому Mongo должна быть **replica set**. Одиночный `mongod` упадет.
- Интеграционные тесты используют `[Category("Integration")]` и `BaseDockerMongoFixtureTest`, который запускает replica set Mongo с помощью Testcontainers.
- Если задана `SC_TESTS_MONGO_CONNSTR`, fixture переиспользуют эту Mongo вместо запуска контейнера. Именно так работает CI (Mongo работает как сервис GitLab; в CI job'е **нет Docker-демона**).
- Локально используй `pwsh ./scripts/run-tests.ps1`: он запускает **одну** общую replica set Mongo и направляет на нее все fixture. Контейнеры на каждую fixture создают состояние гонки (race) и выдают случайные ошибки `ReplicaSet Disconnected`.
- Ошибки вроде `Connection refused` на порту 27017, таймауты `ReplicaSet Disconnected` или убитый по OOM контейнер (`Exited (137)`) — это падения **инфраструктуры**, а не кода.

### 8.2 Изменения схемы и старые документы

Правила **T2** и **T13** (MAJOR): новое поле в документе Mongo или миграция с legacy fallback'ом на пути чтения требуют теста на **документах старой структуры**. Вставь сырой BSON в старом виде, прочитай его новым кодом:

```csharp
[Test]
public async Task Should_use_default_priority_when_document_has_no_priority_field()
{
    // Arrange
    var id = Guid.NewGuid();
    var raw = new BsonDocument { { "_id", new BsonBinaryData(id, GuidRepresentation.Standard) },
                                 { "Name", "legacy" } }; // no "Priority" field: written before the change
    await Database.GetCollection<BsonDocument>("Documents").InsertOneAsync(raw);

    // Act
    var document = await _repository.GetById(id);

    // Assert
    Assert.That(document!.Priority, Is.EqualTo(Priority.Normal));
}
```

Правило **T4** (MINOR, recurring): `null`, **отсутствие (missing)** и `0` — это три разных состояния в Mongo. `Filter.Eq(x => x.Count, 0)` не найдет документ без этого поля. `Filter.Eq(field, null)` находит как `null`, так и отсутствие поля. Покрой все три случая параметризованным тестом; эмулируй «отсутствие», вставляя сырой BSON.

Правило **T15** (MINOR): новый индекс требует теста для чистых окружений (warm-up создает его) и для существующих окружений (миграция создает его). Смотри главу 09 (Модели MongoDB, индексы и безопасные миграции).

---
## 9. Интеграционные тесты с in-process хостом

### 9.1 Стандартный .NET: `WebApplicationFactory`

`Microsoft.AspNetCore.Mvc.Testing` запускает твой реальный `Program` в памяти с `TestServer`. Запросы проходят через реальные middleware, routing, model binding и DI, но без открытия сетевого порта.

```csharp
public class OrdersApiTests
{
    private WebApplicationFactory<Program> _factory = null!;
    private HttpClient _client = null!;

    [OneTimeSetUp]
    public void Start()
    {
        _factory = new WebApplicationFactory<Program>().WithWebHostBuilder(builder =>
        {
            builder.UseEnvironment("Testing");
            builder.ConfigureTestServices(services =>
            {
                services.RemoveAll<IPaymentApi>();
                services.AddSingleton(A.Fake<IPaymentApi>()); // fake only the external service
            });
        });
        _client = _factory.CreateClient();
    }

    [OneTimeTearDown]
    public void Stop()
    {
        _client.Dispose();
        _factory.Dispose();
    }

    [Test]
    public async Task Should_return_404_when_order_does_not_exist()
    {
        // Act
        var response = await _client.GetAsync($"/api/orders/{Guid.NewGuid()}");

        // Assert
        Assert.That(response.StatusCode, Is.EqualTo(HttpStatusCode.NotFound));
    }
}
```

Если ты используешь top-level statements, добавь `public partial class Program;`, чтобы тестовый проект мог сослаться на этот тип.

Почему мы запускаем хост в `[OneTimeSetUp]`, а не в `[SetUp]`: запуск занимает секунды. Тесты в фикстуре делят один хост и должны использовать уникальные данные (новые ID для каждого теста), чтобы не видеть документы друг друга.

### 9.2 В Smartcat: `BaseComponentTest` в PTS

PTS делает то же самое с помощью платформенного билдера хостинга вместо `WebApplicationFactory`
(`src/Tests/Integration/Common/BaseComponentTest.cs`, упрощенно):

```csharp
public abstract class BaseComponentTest : BaseDockerMongoFixtureTest
{
    protected TestServerWrapper TestServer => _testServer!;

    [OneTimeSetUp]
    public void StartTestServer()
    {
        var options = new RunOptions { Roles = new[] { AppRole.Web, AppRole.Processing } };

        _testServer = StandardWebApplicationBuilderConfigurator.Create()
            .UseCommonConfigs()
            .ConfigureModules(logger, options)
            .Module<Smartcat.ProjectTasksService.Testing.WebModule.Module>()
            .UseRebinds(services =>
            {
                services.ReplaceAllWithSingleton<IMongoDatabase>(_ => MongoDatabase); // real Mongo
                services.AddSingleton(SetupSmartcatApi(A.Fake<ISmartcatApiClient>())); // external: fake
                services.AddSingleton(SetupScolConnection(A.Fake<IScolApiClient>()));
                services.AddSingleton(A.Fake<IFeatureFlagsClient>());
            })
            .BuildHost(logger, options)
            .RunTestServer();
    }

    [OneTimeTearDown]
    public void StopTestServer() => _testServer?.Dispose();
}
```

Обрати внимание на правило шва (seam) в действии: собственный код сервиса и Mongo — реальные; API монолита, Scol и feature flags — это fakes. Производная фикстура может переопределить `SetupSmartcatApi`, чтобы настроить ответы.

Затем тест вызывает сервис через его **опубликованный API-клиент**, что заодно проверяет контракт:

```csharp
[OneTimeSetUp]
public void ResolveServices()
{
    _http = TestServer.CreateClient();
    _projectTasksApi = new ProjectTaskServiceConnection(_http).ProjectTasksApi;
}
```

Что нужно помнить о компонентных тестах PTS:
- Они запускают роли Web и Processing с общей базой Mongo; **брокер Kafka не требуется**. Консьюмеры Kafka делают retry без вреда для работы; тесты проверяют (assert) поведение HTTP и Mongo.
- Не заставляй их поднимать собственный контейнер Kafka: в CI нет Docker-демона.

Правило **T9** (MAJOR): новый эндпоинт без соответствующего интеграционного теста.

---

## 10. Тестирование времени и ID

Код, который напрямую вызывает `DateTime.UtcNow` или `Guid.NewGuid()`, сложно тестировать: значение меняется при каждом запуске, а для проверки "истекает через 24 часа" пришлось бы реально ждать 24 часа. Правило **T8** (MINOR) подсвечивает это.

### 10.1 `TimeProvider` и `FakeTimeProvider` (.NET 8+)

```csharp
public sealed class LeaseService(TimeProvider time, TimeSpan lifetime)
{
    private DateTimeOffset _takenAt;

    public void Take() => _takenAt = time.GetUtcNow();
    public bool IsExpired => time.GetUtcNow() - _takenAt >= lifetime;
}
```

```csharp
using Microsoft.Extensions.Time.Testing; // package Microsoft.Extensions.TimeProvider.Testing

[Test]
public void Should_expire_lease_after_lifetime()
{
    // Arrange
    var time = new FakeTimeProvider(new DateTimeOffset(2026, 1, 1, 0, 0, 0, TimeSpan.Zero));
    var service = new LeaseService(time, TimeSpan.FromMinutes(5));
    service.Take();

    // Act
    time.Advance(TimeSpan.FromMinutes(5));

    // Assert
    Assert.That(service.IsExpired, Is.True);
}
```

`FakeTimeProvider` также управляет таймерами, созданными из него (`time.CreateTimer`, `PeriodicTimer`, построенный на этом провайдере в .NET 8+), и таймаутами вроде `Task.Delay(delay, time)` и `task.WaitAsync(timeout, time, ct)`. `Advance` срабатывает для них синхронно, поэтому тест цикла с "retry через 30 секунд" выполняется за миллисекунды.

**В Smartcat:**
- Монолит использует `FakeTimeProvider` в тестах для lock и lease, например в
  `smartcat/Features/Cat/AbbyyLS.SmartCAT.BL.Tests/Projects/ProjectCompletionLockServiceTests.cs`:
  берем lease, вызываем `Advance`, чтобы превысить его время жизни, и проверяем, что lease потерян.
- Конвенция код-ревью в монолите: продуктовый код должен использовать перегрузку `Task.WaitAsync(timeout, TimeProvider, ct)`, чтобы тесты могли вызывать `Advance` для времени вместо ожидания реальных секунд.
- PTS (более старый код) использует свой собственный `IDateTimeProvider` с `UtcNow()`, который мокается через FakeItEasy.

### 10.2 ID

Для ID выбирай один из двух подходов:
- **Тебе не важно значение**: позволь коду самому сгенерировать его, а затем прочитай из результата или перехвати (`Invokes`). Обычно этого достаточно.
- **Тебе важно значение** (сортировка, ключи дедупликации, ключи идемпотентности): внедряй провайдер ID (`IGuidProvider` или `Func<Guid>`) и возвращай фиксированные значения.

**Частая ошибка:** делать assert вида `UpdatedAt > DateTime.UtcNow.AddMinutes(-1)`. Это работает, но это слабая проверка, которая упадет на медленном агенте CI или при паузе отладчика. С фейковыми часами ты можешь проверять через `Is.EqualTo(fixedNow)`.

---
## 11. Асинхронность и конкурентность, детерминированно

### 11.1 Асинхронные тесты

- Тестовые методы возвращают `Task`, и никогда — `async void`.
- Передавай настоящий `CancellationToken`, когда отмена имеет значение; проверяй, что отмененный токен останавливает работу.
- Никогда не используй `Thread.Sleep` или `Task.Delay(1000)` «чтобы дать фоновой работе завершиться». Это медленно и всё равно приводит к нестабильным тестам (flaky). Жди **сигнала**, используя timeout только как подстраховку.

```csharp
// BAD: hope that 500 ms is enough
_ = worker.StartAsync();
await Task.Delay(500);
Assert.That(store.Items, Has.Count.EqualTo(1));

// GOOD: wait for the event you care about
var processed = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
A.CallTo(() => store.Save(A<Item>._)).Invokes(() => processed.TrySetResult());

_ = worker.StartAsync();
await processed.Task.WaitAsync(TimeSpan.FromSeconds(5)); // timeout only protects the CI run
A.CallTo(() => store.Save(A<Item>._)).MustHaveHappenedOnceExactly();
```

Параметр `RunContinuationsAsynchronously` важен: без него продолжение теста может выполниться синхронно в thread воркера прямо внутри `TrySetResult`, что может привести к неожиданным повторным входам (re-entrancy) и дедлокам (deadlocks).

### 11.2 Конкурентность: принудительное чередование

Правило **T3** (MAJOR): новый код с `lock` / `SemaphoreSlim` / `Monitor` требует теста с **намеренной конкуренцией (contention)**. Последовательный вызов метода дважды не проверяет lock.

Трюк заключается в **шлюзе (gate)**: удержи первого вызывающего внутри критической секции, запусти второго, а затем открой шлюз. Теперь чередование (interleaving) детерминировано, а не зависит от удачного стечения обстоятельств в гонке.

```csharp
[Test]
public async Task Should_run_only_one_import_at_a_time_when_called_concurrently()
{
    // Arrange
    var gate = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
    var running = 0;
    var maxRunning = 0;
    A.CallTo(() => _importer.ImportAsync(A<Guid>._, A<CancellationToken>._))
        .ReturnsLazily(async () =>
        {
            var now = Interlocked.Increment(ref running);
            InterlockedMax(ref maxRunning, now);
            await gate.Task;
            Interlocked.Decrement(ref running);
        });
    var service = Get<ImportService>();

    // Act
    var calls = Enumerable.Range(0, 10).Select(_ => service.RunAsync(Guid.NewGuid())).ToArray();
    await Task.Yield();
    gate.SetResult();
    await Task.WhenAll(calls);

    // Assert
    Assert.That(maxRunning, Is.EqualTo(1));
}
```

(`InterlockedMax` — это небольшой хелпер с циклом compare-exchange в тестовом проекте.) Для распределенных блокировок (на два пода) применяется та же идея с двумя экземплярами сервиса, работающими с одной реальной базой Mongo; см. главу 04 (Многопоточность, конкурентность и распределенные блокировки).

### 11.3 Идемпотентность, retry и хеширование

- **T14 (MAJOR) replay test.** Исправление в логике чекпоинтов, обновления состояния или очередей требует теста, который обрабатывает **одни и те же входные данные дважды** (тот же ID сообщения / ключ идемпотентности) и проверяет наличие только одного побочного эффекта (side effect). Kafka доставляет сообщения как минимум один раз (at least once); твой обработчик будет видеть дубликаты. См. главу 07.
- **T17 (MAJOR) retry budget.** Новый код с retry требует теста с N+1 искусственно вызванными ошибками, который проверяет, что цикл **сдается**. Иначе баг превращается в бесконечный цикл retry. Используй `FakeTimeProvider` для задержек backoff.
- **T18 (MAJOR) cross-process hashing.** Кастомный `GetHashCode`, используемый в сохраняемом состоянии или между подами (cross-pod), требует теста, который вычисляет его в двух процессах. Причина: `string.GetHashCode()` **рандомизируется для каждого процесса** в .NET Core. Значение, которое совпадает в рамках одного запуска теста, может отличаться на другом поде. Используй стабильный хеш (например, `XxHash64` или SHA-256 от байтов UTF-8) для всего, что сохраняется или шарится.
- **T16 (MAJOR, AI agents)** — новая точка входа, которая собирает сообщения чата, требует теста, который внедряет сообщение с ролью `System` и проверяет, что оно нормализуется в `User` до того, как попадет в модель.
- **T12 (MAJOR)** — цепочка доступов или кредов (User → Workspace → Organization) требует теста, в котором запись с самым высоким scope **отключена**, а запись уровнем ниже — активна.

---

## 12. Легаси-код: characterization tests и red → green → refactor

### 12.1 Сначала characterization

**Characterization test** фиксирует, что код делает **сегодня**, не оценивая, правильно ли это. Ты пишешь его перед тем, как менять легаси-код, чтобы у тебя был зеленый baseline.

**В Smartcat (правило PTS):** никогда не редактируй продакшен-код, если нет теста, покрывающего поведение, которое ты собираешься изменить.

Как его написать:
1. Вызови код с реалистичными входными данными.
2. Напиши проверку (assertion) со значением, которое заведомо неверно (`Is.EqualTo("?")`).
3. Запусти его. Сообщение об ошибке покажет реальное значение.
4. Подставь реальное значение в assertion. Теперь тест зеленый и жестко фиксирует сегодняшнее поведение.
5. Измени код. Если characterization test падает, реши: это намеренное изменение (обнови тест в том же commit и объясни это) или регрессия (исправь код)?

### 12.2 Регрессионный тест для продакшен-бага

Правило **T11** (MAJOR): commit с фиксом бага без теста, который **падает без этого фикса**. Проверка простая: сделай revert продакшен-изменения локально, запусти тест — он должен быть красным.

### 12.3 Цикл TDD

Из скилла `common-tdd` и правила PTS:

```mermaid
flowchart LR
    R["RED<br/>one failing test<br/>for the next behaviour"] --> G["GREEN<br/>smallest change<br/>that passes"]
    G --> F["REFACTOR<br/>clean names and shape<br/>tests stay green"]
    F --> R
```

- **RED должен падать по правильной причине**: несовпадение в assertion, а не ошибка компиляции или опечатка. Тест, который завершается с ошибкой (error), не является валидным RED.
- **GREEN минимален**: никакого поведения, которого тест не требует.
- **Делай refactor только на зеленом**, перезапускай после каждого шага.
- Маленькие шаги: одно поведение за цикл.
- В конце запусти весь соответствующий набор тестов (suite), а не только новые тесты.
- Зафиксируй доказательства RED → GREEN (падающий assertion, затем успешное прохождение) в отчете или MR.
- **Отказ (opt-out) разрешен и должен быть явным**: изменения только в конфигах, переименования, документация, сгенерированные файлы, поднятие версий. Укажи «no meaningful test: причина». Не пиши фейковый тест только чтобы удовлетворить процесс.

**Взгляд интервьюера:** «Ты всегда используешь TDD?» Сильный ответ — честный: TDD — это дефолт для логики с четкими критериями приемки и для фиксов багов (сначала напиши падающий регрессионный тест). Для исследовательских спайков (exploratory spikes) кандидат пишет тесты после того, как дизайн устоится, а затем проверяет, что каждый тест может упасть.
## 13. Никогда не обращайся к непубличным членам через рефлексию

**В Smartcat (правило T19 в командных правилах ревью тестов):** никогда не пиши тест, который читает или вызывает непубличные члены по имени:

- `GetField` / `GetProperty` / `GetMethod` с `BindingFlags.NonPublic`, а затем `GetValue` / `SetValue` / `Invoke`;
- `Activator.CreateInstance` или `Assembly.GetType("...")` для internal типа по его строковому имени;
- `[UnsafeAccessor]`, делающий то же самое.

```csharp
// BAD: pins a private field name; a rename breaks the test at runtime, not at compile time
var field = typeof(AllowListFilter).GetField("_allowed", BindingFlags.NonPublic | BindingFlags.Instance);
var allowed = (HashSet<string>)field!.GetValue(filter)!;
Assert.That(allowed, Does.Contain("pptx"));
```

Почему это плохо:
- Это тестирует реализацию, а не контракт.
- Переименование сломает тест в **runtime**. Поиск использований и рефакторинги переименования не видят эту строку.
- Потребность в этом обычно означает, что production-код прячет зависимость, которая важна для теста.

Как исправить (в таком порядке):

1. **Проверяй наблюдаемое поведение через публичный API.** Тестируй эффект от allow-листа, а не поле, которое его хранит.

   ```csharp
   Assert.That(filter.IsAllowed("deck.pptx"), Is.True);
   Assert.That(filter.IsAllowed("script.exe"), Is.False);
   ```

2. **Сделай скрытую часть явной.** Вынеси её в отдельный тип или внедряемую зависимость, которую тест сможет создать или подменить.
3. **Только после этого** расширяй видимость до `internal` и добавляй `InternalsVisibleTo` для тестовой сборки.

Серьезность на ревью: **MINOR** по умолчанию; **MAJOR**, если у тестового проекта уже есть `InternalsVisibleTo` для тестируемой сборки, потому что вариант 3 потребовал бы изменения всего одного слова. (Например, PTS уже объявляет `InternalsVisibleTo` для своего тестового проекта в нескольких файлах `.csproj`.)

Допустимые исключения:
- Внутренности **стороннего** пакета, у которого нет публичного API для твоего сценария, вынесенные в **один общий test helper** с комментарием о недостающем API, а не раскопированные по всем тестовым файлам.
- **Архитектурные тесты и тесты конвенций**, которые проверяют только структуру: сканируют типы, проверяют наследование, находят запрещенное переопределение (override), читают атрибуты. Они не читают значения членов и не вызывают их.

```csharp
// Fine: structure only
[Test]
public void Should_seal_all_message_handlers()
{
    var handlers = typeof(Module).Assembly.GetTypes()
        .Where(t => t.IsClass && !t.IsAbstract && typeof(IMessageHandler).IsAssignableFrom(t));

    Assert.That(handlers, Has.All.Matches<Type>(t => t.IsSealed));
}
```

---

## 14. Запуск тестов

### 14.1 Указывай solution, а не project

Тестовые проекты Smartcat импортируют `$(SolutionDir)\.build\TestProject.props`. `$(SolutionDir)` задается при сборке `.sln`, но не всегда корректно работает для голого `.csproj`. Если указать project, эта переменная остается пустой, импорт превращается в `/.build/TestProject.props`, и сборка падает с ошибкой **`MSB4019: The imported project ... was not found`**.

```bash
dotnet test ProjectTasksService.sln                                  # PTS
dotnet test src/Tests/Tests.csproj -p:SolutionDir=$(pwd)/            # escape hatch: trailing slash required
```

### 14.2 VSTest против Microsoft.Testing.Platform (MTP)

Smartcat переводит тестовые проекты на NUnit runner на базе **MTP** через общий файл `.build/TestProject.props` (`EnableNUnitRunner=true`, `OutputType=Exe`, `TestingPlatformDotnetTestSupport=true`). Так как это находится в импортируемом props-файле, ты не увидишь этого в `.csproj`. Проверить можно так:

```bash
rg -l "EnableNUnitRunner|TestingPlatformDotnetTestSupport" --glob "*.props" --glob "*.csproj"
```

### 14.3 Ловушка с фильтром: `-- --filter`

При использовании моста MTP (режим `dotnet test` по умолчанию на сегодня), `--filter` верхнего уровня поглощается драйвером `dotnet test` и **молча игнорируется**. В итоге прогоняется весь набор тестов.

```bash
# CORRECT
dotnet test ProjectTasksService.sln -- --filter "FullyQualifiedName~DeadlineManagerTests"

# WRONG: runs everything, no error
dotnet test ProjectTasksService.sln --filter "FullyQualifiedName~DeadlineManagerTests"
```

Синтаксис фильтров (NUnit адаптер):
- `FullyQualifiedName~Part` (содержит), `FullyQualifiedName=Ns.Fixture.Method` (точное совпадение), `Name~Part`.
- NUnit `[Category("X")]` выбирается через **`TestCategory=X`**, а не `Category=X`.
- Комбинируй через `&` и `|`: `"TestCategory!=Integration&FullyQualifiedName~Scope"`.
- Узнать имена можно через `-- --list-tests`.

**Всегда проверяй количество выполненных тестов.** Ошибка происходит молча; если выполнились все тесты, значит фильтр был проигнорирован.

В нативном режиме MTP (.NET 10 SDK, включенном в `global.json`) `dotnet test --filter` работает без `--`. Классические VSTest-проекты принимают `--filter` на верхнем уровне. Проверяй репозиторий, а не гадай.

### 14.4 Специфичные для репозиториев странности

| Репозиторий | Особенность | Что делать |
|---|---|---|
| FDA (`filedisassembling`) | `dotnet test` молча находит **ноль тестов** (комбинация NUnit + MTP) | `dotnet build src/Tests/Tests.csproj -c Debug`, затем `dotnet vstest ".../Smartcat.FdaService.Tests.dll" --TestCaseFilter:"FullyQualifiedName~X"` |
| Тесты модулей FDA | Нужен `$(SolutionDir)` | Добавь `-p:SolutionDir=$(pwd)/` для restore, build и test |
| Монолит в git worktree | Изолированная сборка (scoped build) не копирует DLL MTP runner-а в общую папку bin; `dotnet test <proj>` падает с `MTP0001` | Запусти один раз полный `pwsh ./buildBackend.ps1`, затем запускай DLL напрямую: `dotnet buildResult/app/bin/X.Tests.dll --filter "FullyQualifiedName~Y"` |
| Интеграционные тесты PTS | Нужна Mongo с replica-set | Выполни `pwsh ./scripts/run-tests.ps1` или задай `SC_TESTS_MONGO_CONNSTR` |

### 14.5 Ритм запуска тестов

1. Во время редактирования: быстрый отфильтрованный запуск одного класса.
2. После крупного изменения: всё, кроме интеграционных тестов (`-- --filter "TestCategory!=Integration"`).
3. Перед тем как считать задачу готовой: полный **неотфильтрованный** запуск, включая интеграционные тесты. Узкий фильтр может скрыть тесты, которые ты сломал в другом месте.

Используй `--no-build`, чтобы перезапустить тесты без пересборки после удачного билда.

---

## 15. Ревью тестов: чек-лист

Навык `review-tests-backend` — это ревьюер, работающий до merge request-а. Его задача не в том, чтобы проверить, проходят ли тесты (это делает CI), а в том, чтобы найти, **чего не хватает или что написано слабо**.

| Правило | Серьезность | Что оно подсвечивает |
|---|---|---|
| T1 | BLOCKER | Новый обработчик/стратегия (или новая ветка типа) без теста |
| T2 | MAJOR | Изменение схемы Mongo без ephemeral/интеграционного теста |
| T3 | MAJOR | Новый lock/семафор без теста на конкурентный доступ (contention) |
| T4 | MINOR | Фильтр по `null` или `0` без тестов для остальных состояний (null / missing / zero) |
| T5 | MINOR | Проверяется только количество вызовов, но не поведение |
| T6 | MAJOR | Создание fake для интерфейса, добавленного в том же merge request |
| T7 | NIT | Имя не описывает поведение (`Test1`) |
| T8 | MINOR | `DateTime.UtcNow` / `Guid.NewGuid()` без внедрения зависимостей; время проверяется без замороженных часов (frozen clock) |
| T9 | MAJOR | Новый endpoint без интеграционного теста |
| T10 | NIT | Assert на сообщения логов |
| T11 | MAJOR | Исправление бага без теста, который падает без этого исправления |
| T12 | MAJOR | Цепочка разрешений (permission chain) без теста «верхний scope отключен, нижний активен» |
| T13 | MAJOR | Путь чтения с legacy-фоллбеком не протестирован на немигрированных документах |
| T14 | MAJOR | Исправление обновления состояния без replay-теста (один и тот же ввод дважды) |
| T15 | MINOR | Новый индекс без тестов на прогрев (warm-up) и миграцию |
| T16 | MAJOR | Pipeline сообщений чата без теста на инъекцию роли `System` |
| T17 | MAJOR | Новый цикл retry без теста «сдается после N попыток» |
| T18 | MAJOR | Новый хэш, используемый между подами, без кросс-процессного теста |

Навык также гласит: проверь репозиторий на наличие файла с прошлыми инцидентами (например, `.claude-review/past-incidents.md`) и относись к его записям как к специфичным для репозитория правилам. Именно так кодовая база проносит собственную историю багов на ревью.

Формат вывода, одна строка на каждую находку:

```
[MAJOR] src/Module/Services/ScopeService.cs — fix to scope status update has no replay test. Rule T14.
```

---
## В Smartcat (сводка)

- **Фреймворки:** NUnit + FakeItEasy в монолите, PTS, WOS, FDA и Scol. В некоторых новых AI-сервисах используется xUnit.
- **Базовые классы:** `BaseTest` (DI + фейки), `BaseEphemeralMongoTest`, `BaseMongoTest`,
  `BaseKafkaTest`, `BaseElasticsearchTest`; в PTS добавлены `BaseDockerMongoFixtureTest` и
  `BaseComponentTest`.
- **Именование:** `Should_<behaviour>[_when_<condition>]`.
- **Структура:** голые `// Arrange`, `// Act`, `// Assert`; ровно один Act; предусловия через `Assume.That`.
- **Проверки:** только constraint model; классические ассерты ломают сборку PTS.
- **Дисциплина:** сначала characterization-тесты, цикл red → green → refactor, mock только на стыках, внедряй провайдеры времени (clock) и ID.
- **Запуск:** натравливай на `.sln`, используй `-- --filter`, проверяй количество выполненных тестов; FDA использует `dotnet vstest`.
- **Ревью:** правила T1–T18 из `review-tests-backend`, плюс правило «никакой рефлексии к непубличным членам».
- **Реальные примеры для чтения:**
  - `project-tasks-service/src/Tests/Services/ProjectTaskStateCalculatorTests.cs` (TestCaseSource)
  - `project-tasks-service/src/Tests/Managers/ProjectTaskDeadlineManagerTests.cs` (BaseTest + FakeItEasy)
  - `project-tasks-service/src/Tests/Integration/SplitScopeCompletionTests.cs` (компонентный тест)
  - `smartcat/Features/Cat/AbbyyLS.SmartCAT.BL.Tests/Projects/ProjectCompletionLockServiceTests.cs`
    (FakeTimeProvider + реальная Mongo)

---

## Уголок собеседований

### Если собеседуют тебя

1. **В чем разница между юнит-тестом и интеграционным тестом? Где ты проводишь границу?**
   Сильный ответ покрывает следующие пункты:
   - Юнит: один класс, внешние стыки заменены, выполняются за миллисекунды, их много.
   - Интеграционные: реальная связка (DI, HTTP pipeline, база данных) для отдельного среза системы.
   - Граница проходит по принципу «что тут может сломаться»: логике запросов нужна реальная БД, бизнес-правилам — нет.
   - Упоминается стоимость диагностики падений, а не только время выполнения.

2. **Что ты закрываешь через mock, а что оставляешь настоящим?**
   - Стыки для mock: другие сервисы, время, рандом, I/O на границе.
   - Оставляем настоящими: тестируемый класс, value objects, легковесные зависимости, базу данных в тестах репозиториев.
   - Опасность использования фейков для интерфейса, спроектированного в том же изменении (фейк копирует твои допущения).

3. **Чем жизненный цикл фикстуры (fixture) NUnit отличается от xUnit, и почему это важно?**
   - NUnit: один экземпляр фикстуры на все тесты (по умолчанию); xUnit: новый экземпляр на каждый тест.
   - Поля утекают между тестами в NUnit, если не сбрасывать их в `[SetUp]`.
   - Существует `FixtureLifeCycle(InstancePerTestCase)`; параллельный запуск через `ParallelScope.All` требует осторожности.

4. **Когда ты используешь `TestCaseSource` вместо `TestCase`?**
   - `TestCase` принимает только константы; `TestCaseSource` принимает объекты, коллекции, records.
   - Источник (Source) должен быть статическим; `TestCaseData.SetName` используется для читаемых имен.
   - Избегай огромных таблиц, за которыми не видно, какое именно правило проверяет строка.

5. **Что возвращает ненастроенный фейк FakeItEasy?**
   - Пустышки (dummy-значения): default для значимых типов, `""` для строк, завершенные таски, фейки для интерфейсов.
   - Не `null` для интерфейсов, поэтому ситуацию «не найдено» нужно настраивать явно.
   - Существуют строгие (strict) фейки, но они делают тесты хрупкими.

6. **Что не так с проверкой только через `MustHaveHappenedOnceExactly`?**
   - Она фиксирует «как», а не «что»; рефакторинг ломает такой тест.
   - Проверяй итоговое состояние; используй верификацию вызовов только когда вызов и есть ожидаемое поведение (опубликовать событие, не вызывать API).

7. **Как ты тестируешь код, который зависит от текущего времени?**
   - Внедряй `TimeProvider` (или интерфейс часов); используй `FakeTimeProvider` и метод `Advance`.
   - Таймеры и перегрузки `Task.Delay`/`WaitAsync`, принимающие `TimeProvider`, управляются через `Advance`.
   - Никаких `Thread.Sleep`, никаких проверок в духе «выполнено в течение минуты».

8. **Как протестировать, что lock действительно предотвращает конкурентное выполнение?**
   - Намеренная конкуренция (contention): множество одновременных вызовов через `Task.WhenAll`.
   - Шлюз (`TaskCompletionSource`), чтобы удерживать первого вызвавшего внутри секции.
   - Измеряй максимальную конкурентность через `Interlocked`; избегай слипов.
   - Для распределенных блокировок (locks): два экземпляра работают с одной реальной БД.

9. **Тебе нужно изменить legacy-метод на 600 строк без тестов. С чего начнешь?**
   - Сначала напишу characterization-тесты, чтобы зафиксировать текущее поведение.
   - Найду или создам стык (seam) (извлеку зависимость, внедрю время).
   - Мелкие шаги рефакторинга на зеленых тестах; затем изменение поведения с новым падающим тестом.

10. **Как протестировать эндпоинт ASP.NET Core end-to-end внутри тестового процесса?**
    - Использовать `WebApplicationFactory<Program>` / `TestServer`, а также `ConfigureTestServices` для замены внешних клиентов.
    - Один хост на фикстуру, уникальные данные для каждого теста.
    - Проверять статус-коды и контракт ответа; использовать реальную БД там, где это дешево.

11. **Тесту нужно значение приватного поля. Что будешь делать?**
    - Не буду использовать рефлексию; проверю через публичное поведение.
    - Если это невозможно, вынесу скрытую часть во внедряемый тип.
    - Крайняя мера: `internal` + `InternalsVisibleTo`.
    - Архитектурные тесты, проверяющие только структуру через рефлексию — это нормально.

12. **Твой `dotnet test --filter X` прогнал все 3 000 тестов. Почему?**
    - Мост раннера MTP: фильтр верхнего уровня молча игнорируется; используй `-- --filter`.
    - Всегда проверяй количество выполненных тестов.
    - Упоминается `TestCategory=` для работы с категориями NUnit.

13. **Как протестировать идемпотентность обработчика Kafka?**
    - Обработать одно и то же сообщение (с тем же ID) дважды, проверить, что сайд-эффект случился только один раз.
    - Семантика at-least-once делает дубликаты нормой; см. главу 07.

14. **Что дает тебе TDD, и когда ты его пропускаешь?**
    - Рано выявляет неверно понятые требования; ты своими глазами видишь, как каждый тест сначала падает.
    - Стадия RED должна падать по правильной причине.
    - Пропускаю для конфигов, переименований, документации, поднятия версий и явно об этом говорю.

### Если собеседуешь ты

**Что спрашивать:** дай кандидату небольшой сервис с репозиторием, часами и внешним API-клиентом и спроси: «Напиши тесты для этого кода. Какие напишешь первыми? Что будешь мокать (fake)?»

**Вопросы на глубину:**
- «Твой фейк возвращает сущность для любого ID. Какая ветвь кода теперь не покрыта тестом?»
- «Этот тест проходит при одиночном запуске, но падает при полном прогоне. Что проверишь в первую очередь?» (общее состояние, порядок, параллельные фикстуры, статические кеши.)
- «Как заставить этот тест с логикой `retry after 30 seconds` выполниться за 10 мс?»
- «Покажи мне, как этот тест упадет, если я откачу твой фикс.»
- «Зачем этому тесту Mongo нужны документы в старом формате?»
- «Что заставит тебя выбрать один интеграционный тест вместо десяти юнит-тестов в этом случае?»

**Зеленые флаги:**
- Выбирает уровень тестирования исходя из рисков, а не по привычке.
- Явно настраивает негативные сценарии (null, выброс исключений, отмененный токен).
- Говорит о детерминированности: внедренное время, шлюзы вместо слипов.
- Проверяет поведение и состояние; использует верификацию вызовов только там, где сам вызов является контрактом.
- Убеждается, что регрессионный тест падает без фикса.

**Красные флаги:**
- «100% покрытие» как самоцель; тесты без осмысленных проверок.
- Использование mock-объектов для тестируемого класса или драйвера Mongo.
- `Thread.Sleep` в тестах; `DateTime.Now` в продуктовом коде с отговоркой «тест иногда флакует».
- Использование рефлексии для чтения приватных полей как нормальная практика.
- Не может объяснить, почему тест падает в CI, но проходит локально.

**Критерии оценки:**

| Сигнал | Junior | Senior | Staff |
|---|---|---|---|
| Выбор уровня тестов | Юнит-тесты на всё подряд | Выбирает юнит-тесты или интеграционные исходя из риска | Проектирует стыки так, чтобы для каждого риска был дешевый уровень тестов |
| Фейки (fakes) | Делает фейки для всего, либо ни для чего | Фейки на стыках, оставляет value objects реальными | Замечает тесты, копирующие допущения (фейки в том же MR), продвигает контрактные тесты |
| Детерминированность | Слипы и retry-логика | Фейковые часы, шлюзы на TCS | Встраивает абстракции для времени/ID в платформу; устраняет целые классы flaky-тестов |
| Legacy-код | Сразу переписывает | Сначала characterization-тесты | Планирует инкрементальные стыки и стратегию тестирования для всего модуля |
| Инструментарий | Запускает тесты только в IDE | Знает про фильтры, категории и ритм CI | Быстро диагностирует сбои раннера, параметров и инфраструктуры CI |
## Упражнения

1. **Найди баги в этом тесте.**

   ```csharp
   private readonly List<Order> _orders = new();

   [Test]
   public async Task Test_Process()
   {
       A.CallTo(() => _repo.Get(A<Guid>._)).Returns(new Order());
       var svc = Get<OrderService>();
       _orders.Add(await svc.Process(Guid.NewGuid()));
       Thread.Sleep(1000);
       Assert.AreEqual(1, _orders.Count);
       A.CallTo(() => _repo.Save(A<Order>._)).MustHaveHappenedOnceExactly();
   }
   ```

2. **Сделай его детерминированным.** `CacheEntry.IsExpired` использует `DateTime.UtcNow`. Измени дизайн и напиши тест для «истекает ровно через 10 минут».

3. **Охарактеризуй легаси-метод.** Тебе дан `string FormatInvoiceNumber(int year, int seq, bool proForma)` без тестов. Опиши characterization тесты, которые ты напишешь перед тем, как менять форматирование для `proForma`.

4. **Тест на contention.** Напиши тест, показывающий, что `ImportService.RunAsync` никогда не запускает два импорта для одного и того же проекта одновременно, без использования `Task.Delay`.

5. **Фикс рефлексии.** Тест читает `_allowedExtensions` с помощью `GetField(..., BindingFlags.NonPublic)`. В тестовом проекте уже есть `InternalsVisibleTo`. Какую severity ты укажешь в ревью, и какой фикс предложишь первым?

6. **Дебаг фильтра.** Команда `dotnet test src/Tests/Tests.csproj --filter "Category=Unit"` падает с ошибкой `MSB4019`. После того как ты это поправишь, она запускает все тесты. Перечисли все проблемы в этой команде.

<details>
<summary>Ответы</summary>

1. Имя `Test_Process` ни о чем не говорит (используй `Should_save_order_when_processing_succeeds`). Нет маркеров AAA. `_orders` — это поле, инициализированное один раз: NUnit шарит инстанс fixture, поэтому список растет от теста к тесту. `Thread.Sleep` бесполезен и работает медленно (вызов уже завершился через `await`). Классический `Assert.AreEqual` фейлит билд PTS; используй `Assert.That(..., Has.Count.EqualTo(1))`. Единственная реальная проверка — это счетчик вызовов; проверяй state заказа (например, `Status == Processed`). Фейк возвращает заказ для любого ID, поэтому ветка «not found» не покрыта (добавь отдельный тест).

2. Инжектируй `TimeProvider` в `CacheEntry` (или в его фабрику). Тест: `FakeTimeProvider` с фиксированным стартом; создай запись; `Advance(TimeSpan.FromMinutes(10) - TimeSpan.FromTicks(1))` → не истекло; `Advance(TimeSpan.FromTicks(1))` → истекло. Два теста, по одному на каждое поведение, границы с обеих сторон.

3. Используй строки `TestCase`, которые покрывают: нормальные year/seq, `seq` с границами padding (1, 9, 10, 999, 1000), `proForma` true и false, границы года. Начни каждый с неправильного ожидаемого значения, прочитай реальное значение из упавшего теста и вставь его. Сначала сделай commit зеленых тестов, затем измени ветку `proForma` с новым падающим тестом для нового формата, и намеренно обнови только строки для `proForma`.

4. Сделай mock импортера с помощью `ReturnsLazily`, который инкрементирует счетчик через `Interlocked`, записывает максимум и ждет гейт `TaskCompletionSource`. Запусти 10 вызовов для одного и того же ID проекта, сделай yield, отпусти гейт, `await Task.WhenAll`, проверь, что максимум равен 1. Добавь второй тест с разными ID проектов, который проверяет, что максимум больше 1, если дизайн допускает параллельные импорты разных проектов.

5. MAJOR, потому что `InternalsVisibleTo` уже существует (fallback был изменением одного слова). Но первый фикс — это все равно первый вариант: проверяй через публичный API (`IsAllowed("x.pptx")` true, `IsAllowed("x.exe")` false). Если список должен быть виден, вынеси его в инжектируемый тип.

6. Если указать таргетом `.csproj`, то `$(SolutionDir)` останется пустым → `MSB4019`; указывай таргетом `.sln` или передавай `-p:SolutionDir=<root>/`. Флаг `--filter` верхнего уровня игнорируется под MTP-бриджем → используй `-- --filter`. `Category=Unit` — неправильная property; категории NUnit используют `TestCategory=Unit`. Ну и проверь количество выполненных тестов, чтобы убедиться, что фильтр сработал.

</details>

---

## Итоги

- Выбирай уровень теста по принципу «что может сломаться»: логика → unit, запросы → реальная Mongo, эндпоинты → in-process хост.
- NUnit по умолчанию шарит один инстанс fixture между тестами; сбрасывай state в `[SetUp]`.
- Только constraint model (`Assert.That`); классические ассерты фейлят билд PTS.
- Моки FakeItEasy свободные (loose) и возвращают dummies, а не `null`; настраивай негативные пути явно.
- Проверяй поведение и state; верифицируй вызовы только тогда, когда вызов — это контракт.
- Делай mock только на стыках (seams); никогда не делай mock тестируемого класса, value objects или интерфейсов из того же MR.
- Инжектируй `TimeProvider` и провайдеры ID; используй `FakeTimeProvider.Advance` вместо слипов.
- Делай concurrency детерминированным с помощью гейтов (`TaskCompletionSource`) и `Task.WhenAll`.
- Пиши characterization тесты перед изменением легаси-кода; regression тест должен падать без фикса.
- Никакой рефлексии в непубличные члены: сначала публичный API, затем вынесение зависимости, `InternalsVisibleTo` — в последнюю очередь.
- Запускай тесты через `.sln`, используй `-- --filter`, проверяй количество выполненных тестов; для FDA нужен `dotnet vstest`.

Колода Anki: anki/10-testing.txt
