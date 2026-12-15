<!-- src-sha256: cc58edf2cdfd -->
# 01. C# и рантайм .NET: вопросы на знание основ для собеседования

## Почему эта глава важна

Почти каждое .NET-собеседование начинается с этого. На скрининге спрашивают "value type или reference type?",
а на техническом интервью — "почему это замыкание трижды вывело 3?". Эти вопросы кажутся
простыми, но они быстро показывают, есть ли у кандидата правильная ментальная модель рантайма или он просто
заучил фразы. В реальной работе эта же модель объясняет баги на проде: потерянный апдейт из-за
изменяемого ключа словаря, утечку памяти из-за подписки на событие или запрос, который выполняется пять раз
из-за отложенного выполнения.

## Чему ты научишься

- Объяснять, где значения живут в памяти, и почему фраза "структуры живут на стеке" верна лишь отчасти.
- Писать правильное сравнение на равенство (`Equals`, `GetHashCode`, `==`) и знать, когда `record` делает это за тебя.
- Использовать nullable reference типы, `required` и `init` так, как это делают в коде Smartcat.
- Замечать классические ловушки: захват в замыкании, множественное перечисление, `throw ex`, финализаторы и boxing.
- Выбирать коллекцию по её сложности и паттерну чтения/записи (включая `FrozenDictionary`).
- Отвечать на дополнительные вопросы уровня Senior и Staff, а также задавать их в роли интервьюера.

---

## Value types и reference types

**Концепция.** *Value type* (`struct`, `enum`, примитивы вроде `int`, `double`, `bool` и
`record struct`) хранит свои данные напрямую. *Reference type* (`class`, `record`, `interface`,
`delegate`, массивы, `string`) хранит ссылку (указатель, которым управляет сборщик мусора) на объект в
управляемой куче (managed heap).

Присваивание копирует значение. Для value type значение — это *и есть* данные. Для reference type
значение — это ссылка, поэтому две переменные указывают на один и тот же объект.

```csharp
public struct PointStruct { public int X; }
public class PointClass { public int X; }

var s1 = new PointStruct { X = 1 };
var s2 = s1;          // полная копия
s2.X = 2;
Console.WriteLine(s1.X); // 1

var c1 = new PointClass { X = 1 };
var c2 = c1;          // копия ссылки
c2.X = 2;
Console.WriteLine(c1.X); // 2
```

**Почему это важно.** Семантика копирования решает, будет ли изменение видно другому коду. Большинство багов
вида "моё изменение потерялось" со структурами возникают из-за изменения копии.

```csharp
var points = new List<PointStruct> { new() { X = 1 } };
// points[0].X = 5;   // ошибка компиляции CS1612: индексатор возвращает копию
var p = points[0];
p.X = 5;              // изменяет только локальную копию
points[0] = p;        // ты должен записать её обратно
```

**Частая ошибка:** делать большую структуру (например, 64 байта) "ради производительности". Каждое присваивание,
передача параметра и возврат из метода копируют её. Рекомендации Microsoft: используй структуру, когда тип маленький
(около 16 байт или меньше), логически представляет собой одно значение, неизменяем (immutable) и редко подвергается boxing'у.

**Совет:** делай структуры `readonly struct`. Тогда компилятор гарантирует отсутствие изменений полей и может
избежать *защитных копий* (скрытых копий, которые компилятор делает при вызове метода у структуры
через `readonly`-поле или `in`-параметр, потому что метод мог бы изменить структуру).

```csharp
public readonly struct Money
{
	public Money(decimal amount, string currency)
	{
		Amount = amount;
		Currency = currency;
	}

	public decimal Amount { get; }
	public string Currency { get; }
}
```

### Передача по ссылке: `ref`, `out`, `in`

| Модификатор | Должен быть задан до вызова | Вызываемый метод может писать | Типичное использование |
|---|---|---|---|
| (нет) | да | пишет в копию | обычный случай |
| `ref` | да | да, вызывающий код это видит | swap, обновление большой структуры in-place |
| `out` | нет | обязан записать | `TryParse`, `TryGetValue` |
| `in` | да | нет (ссылка только для чтения) | передача большой readonly структуры без копирования |

Не путай "reference type" с "передачей по ссылке". Параметр `List<int>` — это reference type,
передаваемый *по значению*: вызываемый метод получает копию ссылки. Он может изменить содержимое списка,
но `list = new List<int>()` внутри вызываемого метода не повлияет на вызывающий код.

---

## Стек и куча (и почему фраза "структуры живут на стеке" — это упрощение)

**Концепция.** На собеседованиях говорят: "value types живут на стеке, ссылочные типы живут в
куче". Правильная версия: **значение живет там же, где живет его контейнер**.

- Локальная переменная типа value type обычно находится на стеке (или только в регистре процессора).
- *Поле* класса типа value type живет внутри этого объекта класса, в куче.
- Массив структур (`PointStruct[]`) — это один объект в куче со структурами внутри (inline).
- Локальная переменная, захваченная лямбдой, или переменная в `async` / итераторе, которая живет между
  вызовами `await` / `yield`, перемещается в сгенерированный компилятором класс в куче.
- Упакованный (boxed) value type — это объект в куче.
- И в обратную сторону: начиная с .NET 9 и еще больше в .NET 10, JIT делает *escape analysis* (он
  проверяет, что объект никогда не покидает метод) и может выделять некоторые небольшие объекты ссылочных типов
  на стеке.

```csharp
public class Order
{
	public Money Total;          // структура, хранится внутри объекта Order в куче
}

public static Func<int> MakeCounter()
{
	var count = 0;               // локальная переменная типа value type...
	return () => ++count;        // ...захвачена, поэтому живет в объекте замыкания в куче
}
```

**Почему это важно.** Расположение в стеке или куче — это деталь реализации. Контракт языка говорит
о *семантике копирования* и *времени жизни*. Интервьюер, задающий этот вопрос, хочет услышать, что ты понимаешь
разницу между контрактом и реализацией.

**Частая ошибка:** говорить "структуры быстрее, потому что они на стеке". Они быстрее только
тогда, когда позволяют избежать аллокации *и* при этом достаточно малы, чтобы копирование было дешёвым.

**Совет:** на собеседовании дай короткий ответ, а затем уточнение: "Локальные переменные value-типов обычно
живут на стеке, но настоящее правило звучит так — значение живет внутри своего контейнера; захваченные локальные переменные и
локальные переменные в async переезжают в кучу."

---

## Boxing и unboxing

**Концепция.** *Boxing* (упаковка) преобразует value type в `object` или в реализуемый им интерфейс.
Рантайм выделяет объект в куче и копирует значение в него. *Unboxing* (распаковка) — это явный каст обратно;
он проверяет тип и копирует значение наружу.

```csharp
int number = 42;
object boxed = number;       // аллокация + копия
int back = (int)boxed;       // проверка типа + копия
// long wrong = (long)boxed; // InvalidCastException: unboxing должен использовать точный тип
```

Где прячется boxing:

| Код | Есть boxing? | Почему |
|---|---|---|
| `ArrayList.Add(5)` | да | параметр имеет тип `object` |
| `List<int>.Add(5)` | нет | это generic, `T` — это `int` |
| `IComparable c = 5;` | да | конвертация к интерфейсу |
| `void M<T>(T x) where T : IComparable<T>` затем `x.CompareTo(y)` | нет | вызов с ограничениями (constrained call) |
| `$"{count}"` в C# 10+ | нет | обработчики интерполированных строк (interpolated string handlers) избегают этого |
| `string.Format("{0}", count)` | да | параметр имеет тип `object` |
| `struct` в качестве ключа в `Dictionary` без `IEquatable<T>` | да, при каждом `Equals` | дефолтный `ValueType.Equals(object)` |

**Частая ошибка:** структура без `IEquatable<T>` и без переопределенного `GetHashCode` используется в качестве
ключа словаря. Дефолтный `ValueType.Equals` делает boxing и может использовать рефлексию по полям. Это медленно
и создает мусор.

**Совет:** для ключей-структур используй `readonly record struct`. Он реализует `IEquatable<T>` и
хороший `GetHashCode` за тебя.

```csharp
public readonly record struct SegmentKey(Guid DocumentId, int SegmentNumber);

var cache = new Dictionary<SegmentKey, string>();
cache[new SegmentKey(documentId, 7)] = "translated text";
```

---
## Строки: иммутабельность и интернирование

**Концепция.** `string` — это reference type, но ведет он себя как value type: он *иммутабелен*. Любое
«изменение» создает новую строку. `==` для двух переменных типа `string` сравнивает содержимое, так как `string`
перегружает этот оператор.

```csharp
var a = "hello";
var b = string.Concat("hel", "lo".AsSpan()); // создается в runtime
Console.WriteLine(a == b);                      // True, сравнение по содержимому
Console.WriteLine(ReferenceEquals(a, b));       // False, разные объекты
Console.WriteLine((object)a == (object)b);      // False, сравнение по ссылке
```

*Интернирование* означает, что runtime хранит один общий инстанс для каждого уникального литерала. Все литералы
`"hello"` в assembly указывают на один и тот же объект. Строки, созданные в runtime, не интернируются,
если только ты не вызовешь `string.Intern`, а интернированные строки остаются в памяти на время жизни процесса.

**Почему это важно.** Иммутабельность делает строки безопасными для шаринга между threads и безопасными как ключи
dictionary. Цена за это — аллокации в циклах.

```csharp
// ПЛОХО: O(n^2) копирований, n аллокаций
var result = "";
foreach (var segment in segments)
	result += segment.Text;

// ХОРОШО
var builder = new StringBuilder();
foreach (var segment in segments)
	builder.Append(segment.Text);
var text = builder.ToString();

// ТАКЖЕ ХОРОШО для известной последовательности
var joined = string.Join(" ", segments.Select(segment => segment.Text));
```

**Частая ошибка:** сравнение пользовательского ввода через `ToLower() == "value"`. Это дает аллокации и
зависит от культуры (проблема турецкой "I"). Используй
`string.Equals(input, "value", StringComparison.OrdinalIgnoreCase)`. Для ключей dictionary используй
`StringComparer.OrdinalIgnoreCase`.

**Совет:** для идентификаторов, кодов, расширений файлов и значений протоколов используй `Ordinal` или
`OrdinalIgnoreCase`. Используй culture-aware сравнение только для текста, который ты показываешь людям и сортируешь.
Для переводческой платформы это особенно актуально: коды языков, такие как `en-US`, — это значения протоколов, а не
человеческий текст.

---

## Эквивалентность: `==`, `Equals`, `GetHashCode`

**Концепция.** В .NET есть два вида эквивалентности:

- *Reference equality* (по ссылке): один и тот же объект (`ReferenceEquals`, дефолтный `==` для классов).
- *Value equality* (по значению): одинаковое содержимое (переопределение `Equals`, `IEquatable<T>`, records, `string`).

`==` — это оператор, который резолвится в **compile time** из статических типов. `Equals` — виртуальный метод,
который резолвится в **runtime**. Они могут давать разные результаты.

```csharp
object x = "abc";
object y = string.Concat("ab", "c".AsSpan());
Console.WriteLine(x == y);       // False: object == object это сравнение по ссылке
Console.WriteLine(x.Equals(y));  // True: выполняется переопределенный string.Equals
```

**Контракт `GetHashCode`:**

1. Если `a.Equals(b)` равно true, то `a.GetHashCode() == b.GetHashCode()` **должно** быть true.
2. Одинаковые хеш-коды **не** означают, что объекты равны (коллизии разрешены).
3. Хеш-код не должен меняться, пока объект является ключом в hash-based коллекции.

Нарушишь правило 1, и `Dictionary` / `HashSet` потеряют элементы: они будут искать их не в том bucket. Нарушишь правило 3
(мутабельный ключ), и элемент станет невозможно найти или удалить.

```csharp
public sealed class LanguagePair : IEquatable<LanguagePair>
{
	public LanguagePair(string source, string target)
	{
		Source = source;
		Target = target;
	}

	public string Source { get; }
	public string Target { get; }

	public bool Equals(LanguagePair? other) =>
		other is not null
		&& string.Equals(Source, other.Source, StringComparison.OrdinalIgnoreCase)
		&& string.Equals(Target, other.Target, StringComparison.OrdinalIgnoreCase);

	public override bool Equals(object? obj) => Equals(obj as LanguagePair);

	public override int GetHashCode() => HashCode.Combine(
		StringComparer.OrdinalIgnoreCase.GetHashCode(Source),
		StringComparer.OrdinalIgnoreCase.GetHashCode(Target));
}
```

Обрати внимание, что хеш использует то же case-insensitive правило, что и `Equals`. Если `Equals` игнорирует регистр, а
`GetHashCode` нет, нарушается правило 1.

**Частая ошибка:** мутабельный ключ.

```csharp
var key = new MutableKey { Id = 1 };
var set = new HashSet<MutableKey> { key };
key.Id = 2;                      // хеш-код меняется
Console.WriteLine(set.Contains(key)); // False, элемент "потерян" внутри set
```

**Совет:** если переопределяешь `Equals`, переопределяй и `GetHashCode` (компилятор выдаст предупреждение, а с
`TreatWarningsAsErrors` билд упадет). Сделай тип иммутабельным или используй record.

---
## Records, `init` и `required`

**Концепция.** `record` (C# 9) — это класс, для которого компилятор генерирует сравнение по значению, `ToString`, деконструкцию и неразрушающее изменение через `with`. `record struct` (C# 10) — то же самое для значимых типов.

```csharp
public sealed record TranslationRequest(Guid DocumentId, string TargetLanguage);

var first = new TranslationRequest(documentId, "de");
var second = first with { TargetLanguage = "fr" };   // новый объект, first не изменился
Console.WriteLine(first == new TranslationRequest(documentId, "de")); // True
```

Что сравнивает record: все поля экземпляра плюс `EqualityContract` (тип времени выполнения), поэтому базовый record и производный record с одинаковыми значениями не равны.

**Ловушка: сравнение поверхностное.** Свойство `List<string>` сравнивается по ссылке.

```csharp
public sealed record Batch(string Name, List<string> Items);

var one = new Batch("a", new List<string> { "x" });
var two = new Batch("a", new List<string> { "x" });
Console.WriteLine(one == two); // False: два разных объекта List
```

`with` тоже работает поверхностно: копия делит тот же список. Если тебе нужна семантика значений для коллекции внутри record, используй неизменяемую коллекцию и напиши `Equals` самостоятельно, либо не держи коллекции в record, где важно сравнение.

**Аксессоры `init`** (C# 9) позволяют задавать свойство только при инициализации объекта.
**Члены `required`** (C# 11) заставляют вызывающий код задавать их в инициализаторе объекта. Компилятор это проверяет.

```csharp
public sealed class ExportSettings
{
	public required string Format { get; init; }
	public required Guid AccountId { get; init; }
	public int MaxFileSizeMb { get; init; } = 100;
}

var settings = new ExportSettings { Format = "xliff", AccountId = accountId };
// var broken = new ExportSettings { Format = "xliff" }; // ошибка CS9035: требуется AccountId
```

`required` — это про то, что поле *задано*, а не про то, что оно *не null*. Вызывающий код обязан передать `required Guid? ProjectId`, но `null` — это валидное значение. Это удобно: заставляет каждый вызывающий код принять решение, даже если это решение — "без проекта".

Конструктор, который задает все required-члены, может сообщить об этом компилятору с помощью `[SetsRequiredMembers]`. Используй это осторожно: компилятор начинает тебе доверять.

**Частая ошибка:** `{ get; set; }` на всем "потому что это нужно сериализатору". Современные сериализаторы (`System.Text.Json`, C#-драйвер MongoDB) работают с `init`-сеттерами.

### **В Smartcat**: `required` + `init` в моделях

Стиль кода Smartcat (`backend-smartcat-codestyle`) гласит: **Mongo-модели используют `required` + `init` для обязательных полей**, вместе с `[BsonElement("camelCase")]`, `[BsonRequired]` для non-nullable полей и `[BsonIgnoreIfDefault]` для опциональных. Правило D16 в `review-dotnet-style` помечает публичный `{ get; set; }` в классе, замапленном на Mongo, как MINOR, и рекомендует использовать фабричные методы для изменений.

```csharp
public sealed class TranslationJobDocument
{
	[BsonId, BsonRequired]
	public required ObjectId Id { get; init; }

	[BsonElement("accountId"), BsonRequired]
	public required Guid AccountId { get; init; }

	[BsonElement("status"), BsonRepresentation(BsonType.String)]
	public required TranslationJobStatus Status { get; init; }

	[BsonElement("comment"), BsonIgnoreIfNull]
	public string? Comment { get; init; }
}
```

Реальный пример — `smartcat/Features/Cat/Core.Contract/Progress/Models/DocumentStageUserProgress.cs`: он использует `required` вместе с nullable типами (`required Guid? ProjectId { get; init; }`), как раз для случая "должно быть задано, может быть null".

Contracts и DTO отличаются: стайл-гайд говорит, что у request DTO нет конструкторов, зато есть публичные сеттеры и нет атрибутов. Классы конфигов используют `required` + `init`. Правило D6 также рекомендует `sealed record` для объектов, передаваемых через границы `await`, чтобы никто не изменил их посреди async-флоу.

---

## Nullable reference types (NRT)

**Концепция.** Со включенным `<Nullable>enable</Nullable>` (или `#nullable enable` в файле), `string` означает "не null", а `string?` означает "может быть null". Компилятор делает *flow analysis* и выдает предупреждение, когда ты можешь разыменовать null или присвоить null в non-nullable переменную.

Это исключительно фича **compile-time**. В рантайме `string` и `string?` — это один и тот же тип. Вызывающий код с выключенным NRT, десериализатор или рефлексия все еще могут подсунуть тебе `null`.

```csharp
#nullable enable

public sealed class SegmentFormatter
{
	public string Format(string text, string? comment)
	{
		if (comment is null)
			return text;

		return $"{text} ({comment.Trim()})";   // нет предупреждений: flow analysis знает, что comment не null
	}
}
```

Полезные инструменты:

| Tool | Meaning |
|---|---|
| `x!` (null-forgiving) | "Я знаю, что это не null". Глушит предупреждение, не добавляет проверку. |
| `default!` | инициализация non-nullable поля, которое задается позже (например, фреймворком) |
| `[NotNullWhen(true)]` | на `out`-параметре метода `TryGet` |
| `[MaybeNullWhen(false)]` | значение `out` может быть null, если метод возвращает false |
| `[MemberNotNull(nameof(_x))]` | этот метод гарантирует, что `_x` задано |
| `ArgumentNullException.ThrowIfNull(x)` | рантайм-защита на границах публичного API |

```csharp
public bool TryGetTranslation(string key, [NotNullWhen(true)] out string? translation)
{
	return _translations.TryGetValue(key, out translation);
}
```

**Частая ошибка:** использовать `!`, чтобы просто убрать предупреждения. Каждый `!` — это утверждение, которое компилятор не может проверить. На ревью спрашивай "почему это не null здесь?" для каждого `!` в новом коде.

**Совет:** NRT защищает тебя внутри твоего кода. На границах (публичный API, десериализованный инпут, легаси-вызовы) все равно делай валидацию.

### **В Smartcat**: NRT пофайлово в монолите, попроектно в сервисах

- В монолите NRT **не** включен на весь проект. Стайл-гайд говорит: добавляй `#nullable enable` в начало новых файлов (в `smartcat/Features` таких файлов уже сильно больше тысячи), а когда меняешь старый файл, можешь использовать `#nullable restore` вокруг нового кода.
- Более новые сервисы, такие как `project-tasks-service` и `smartcat-ai-agents`, задают `<Nullable>enable</Nullable>` в `Directory.Build.props`.
- Все они используют `TreatWarningsAsErrors=true`. Поэтому nullable-предупреждение — это ошибка сборки. Якорь `review-dotnet-style` говорит прямо: "Если что-то связанное с nullable компилируется, значит оно корректно". Поэтому ревью фокусируется на `!` и на границах, а не на предупреждениях.

---
## Дженерики: ограничения и вариантность

**Концепция.** Дженерики дают типобезопасность без boxing'а. Рантайм создает одну общую
реализацию для всех аргументов ссылочных типов и свою специализированную для каждого значимого типа.
Именно поэтому в `List<int>` нет boxing'а.

### Ограничения

| Ограничение | Значение |
|---|---|
| `where T : class` / `class?` | ссылочный тип |
| `where T : struct` | значимый тип без null |
| `where T : notnull` | любой тип без null |
| `where T : unmanaged` | значимый тип без ссылок внутри (можно использовать с указателями, `stackalloc`) |
| `where T : new()` | есть публичный конструктор без параметров |
| `where T : SomeBase` | наследуется от этого класса |
| `where T : IComparable<T>` | реализует этот интерфейс |
| `where T : allows ref struct` (C# 13) | аргумент типа может быть `ref struct`, например `Span<T>` |

```csharp
public static T MaxBy<T>(IReadOnlyList<T> items) where T : IComparable<T>
{
	if (items.Count == 0)
		throw new ArgumentException("Empty list", nameof(items));

	var max = items[0];
	for (var index = 1; index < items.Count; index++)
	{
		if (items[index].CompareTo(max) > 0)
			max = items[index];
	}

	return max;
}
```

Начиная с C# 11, в интерфейсах могут быть `static abstract` члены. Это открывает путь для *generic math*
(`INumber<T>`): один метод `Sum<T>` работает и для `int`, и для `decimal`, и для `double`.

### Вариантность: `out` и `in`

- **Ковариантность (`out T`)**: ты можешь использовать более производный тип там, где ожидается менее производный.
  `IEnumerable<string>` является `IEnumerable<object>`. Разрешено только когда `T` находится в выходных
  позициях.
- **Контравариантность (`in T`)**: наоборот. `Action<object>` можно использовать как `Action<string>`;
  `IComparer<object>` как `IComparer<string>`. Разрешено только когда `T` находится во входных позициях.
- **Инвариантность**: `List<T>` не является ни тем, ни другим. `List<string>` — это не `List<object>`, потому что `List<T>`
  и читает, и пишет `T`.

```csharp
IEnumerable<string> names = new List<string> { "a" };
IEnumerable<object> objects = names;            // OK, ковариантность

Action<object> log = value => Console.WriteLine(value);
Action<string> logString = log;                 // OK, контравариантность

// List<object> list = new List<string>();      // ошибка компиляции, инвариантность
```

Правила: вариантность работает только на **интерфейсах и делегатах**, и только для аргументов
**ссылочного типа**. `IEnumerable<int>` не является `IEnumerable<object>`.

**Ловушка: ковариантность массивов.** Массивы были ковариантными еще до появления дженериков, и это не
типобезопасно:

```csharp
object[] items = new string[1];
items[0] = 42;   // компилируется, бросает ArrayTypeMismatchException в рантайме
```

**Совет:** как легко запомнить: `out` = "выходит из интерфейса" (возвращаемые значения), `in` = "заходит
в интерфейс" (параметры).

---

## Делегаты, события, лямбды и замыкания

**Концепция.** *Делегат* — это типобезопасная ссылка на метод (плюс целевой объект для методов
экземпляра). Делегаты могут быть *multicast*: `+=` строит список вызовов. `Func<>`, `Action<>` и
`Predicate<T>` — это стандартные обобщенные делегаты.

*Событие (event)* — это поле-делегат с ограниченным доступом: внешний код может делать только `+=` и `-=`; только
класс-владелец может вызывать его или заменять.

```csharp
public sealed class DocumentImporter
{
	public event EventHandler<DocumentImportedEventArgs>? DocumentImported;

	public void Import(Document document)
	{
		// ... import ...
		DocumentImported?.Invoke(this, new DocumentImportedEventArgs(document.Id));
	}
}
```

`?.Invoke` читает поле один раз, поэтому это безопасно, даже если другой thread отпишется между проверкой и
вызовом.

**Утечка памяти:** издатель держит ссылку на каждого подписчика через делегат.
Долгоживущий издатель (синглтон, статическое событие) будет держать короткоживущих подписчиков в памяти вечно, если
они никогда не отписываются.

```csharp
public sealed class EditorSession : IDisposable
{
	private readonly DocumentImporter _importer;   // синглтон

	public EditorSession(DocumentImporter importer)
	{
		_importer = importer;
		_importer.DocumentImported += onImported;
	}

	public void Dispose() => _importer.DocumentImported -= onImported;   // без этого будет утечка

	private void onImported(object? sender, DocumentImportedEventArgs args) { /* ... */ }
}
```

### Замыкания и ловушка захвата (capture)

*Замыкание (closure)* — это лямбда, которая использует переменную из внешней области видимости. Компилятор переносит переменную
в сгенерированный класс ("display class"), и лямбда с методом разделяют **одну и ту же
переменную**, а не копию ее значения.

```csharp
var actions = new List<Action>();
for (var i = 0; i < 3; i++)
	actions.Add(() => Console.Write(i));

foreach (var action in actions)
	action();          // выведет 333
```

Здесь одна переменная `i` на весь цикл `for`, и когда действия выполняются, она равна 3. С `foreach` всё иначе,
начиная с C# 5: каждая итерация получает новую переменную, поэтому тот же код с `foreach` выведет `012`.

```csharp
for (var i = 0; i < 3; i++)
{
	var copy = i;      // новая переменная на каждую итерацию
	actions.Add(() => Console.Write(copy));
}
```

Другие последствия захвата:

- Аллокации: каждый захват создает объект в куче (heap). В hot paths это имеет значение.
- Время жизни: захваченный `this` или большой объект живет так же долго, как и делегат.
- Потокобезопасность: две лямбды, запущенные в разных thread'ах, делят захваченную переменную.

**Совет:** `static` лямбды (C# 9) не могут ничего захватывать. Компилятор пресекает случайные захваты.

```csharp
var ids = documents.Select(static document => document.Id);
```

### В Smartcat: замыкания и идентичность между подами

Правило `review-architecture` A3 ругается на лямбды и экземпляры `Func<>`, используемые как идентификаторы узлов workflow в
`smartcat-ai-agents`: замыкание — это новый объект на каждом поде, поэтому его идентичность нестабильна между
подами. Используй стабильные строки `Name` / `Id`. Это тот же самый урок про захват переменных, только на распределенном уровне.

---
## LINQ: отложенное выполнение, многократное перечисление, `IEnumerable` vs `IQueryable`

**Концепция.** Большинство операторов LINQ (`Where`, `Select`, `OrderBy`, `Take`) — *отложенные*: они строят pipeline и ничего не делают, пока ты его не перечислишь. Операторы, которые возвращают одно значение или новую коллекцию (`ToList`, `ToArray`, `Count`, `First`, `Any`, `Sum`), выполняют pipeline *немедленно*.

```csharp
var threshold = 10;
var query = numbers.Where(number => number > threshold);  // пока ничего не выполняется
threshold = 100;
var result = query.ToList();     // выполняется сейчас, с threshold = 100
```

### Многократное перечисление

Каждое перечисление запускает весь pipeline заново. Если источник — это запрос к базе данных, HTTP-поток или тяжелый `Select`, ты платишь за это несколько раз. Если источник изменится, результаты могут отличаться.

```csharp
// ПЛОХО: запрос выполняется дважды (и каждый раз может возвращать разные данные)
IEnumerable<Segment> untranslated = repository.QuerySegments().Where(segment => !segment.IsConfirmed);
if (untranslated.Any())
	logger.LogInformation("Untranslated: {Count}", untranslated.Count());

// ХОРОШО
var untranslatedList = repository.QuerySegments().Where(segment => !segment.IsConfirmed).ToList();
if (untranslatedList.Count > 0)
	logger.LogInformation("Untranslated: {Count}", untranslatedList.Count);
```

**Совет:** принимай `IEnumerable<T>` только если перечисляешь один раз. Если тебе нужно перечислить несколько раз или нужен `Count`, принимай `IReadOnlyCollection<T>` или `IReadOnlyList<T>` и позволь вызывающему коду материализовать коллекцию.

### `IEnumerable<T>` vs `IQueryable<T>`

| | `IEnumerable<T>` | `IQueryable<T>` |
|---|---|---|
| Лямбды компилируются в | делегаты (`Func<T, bool>`) | деревья выражений (`Expression<Func<T, bool>>`) |
| Где выполняется | в памяти процесса | транслируется провайдером (EF Core, MongoDB driver) |
| Неизвестный метод в лямбде | просто выполняется | провайдер не может его транслировать, обычно кидает исключение |
| Фильтрация | после загрузки всех строк | в базе данных |

```csharp
// Фильтр выполняется в MongoDB
var active = collection.AsQueryable().Where(job => job.Status == JobStatus.Active).ToList();

// AsEnumerable переключает в in-memory: всё после него выполняется в твоём процессе
var all = collection.AsQueryable().AsEnumerable().Where(job => job.Status == JobStatus.Active).ToList();
```

**Частая ошибка:** метод репозитория возвращает `IEnumerable<T>`, построенный из `IQueryable<T>`, и вызывающий код добавляет `.Where(...)`. Этот дополнительный фильтр выполнится в памяти после того, как будет загружена вся коллекция. Правило `review-architecture` A21 ("unbounded full-collection scan") подсвечивает последствия этого.

**Мелкие правила, которые подсвечивают ревьюеры** (`review-dotnet-style` D9): используй `Any(predicate)` вместо `Where(predicate).Any()` и `Any()` вместо `Count() > 0`. `Count()` на том, что не является коллекцией, перечислит всё; `Any()` остановится на первом элементе.

### В Smartcat: лямбды и чтения из Mongo

- Имена параметров лямбд: `projectCosts.Sum(pc => pc.Amount)`, а не `_ => _.Amount`. Подчеркивание предназначено только для параметра, который не используется (`backend-smartcat-codestyle`).
- Фильтры Mongo: всегда типизированные (`Builders<T>.Filter` или лямбда), никогда не собирай BSON руками для Guid-ов, потому что Smartcat хранит `Guid` в легаси-бинарном формате C# (`smartcat/.claude/rules/mongo.md`). Типизированный фильтр — это трансляция выражений в стиле LINQ, идея `IQueryable` на практике.

---

## Исключения

### `throw` vs `throw ex`

```csharp
try
{
	await importer.ImportAsync(file, cancellationToken);
}
catch (IOException exception)
{
	logger.LogError(exception, "Import failed for {FileId}", file.Id);
	throw;            // ХОРОШО: сохраняет оригинальный stack trace
	// throw exception; // ПЛОХО: stack trace теперь начинается отсюда
}
```

`throw ex` сбрасывает stack trace на текущую строку, поэтому ты теряешь место, где ошибка произошла на самом деле. Если тебе нужно пробросить её позже (например, после перехвата в другом thread), используй `ExceptionDispatchInfo.Capture(exception).Throw()`. Чтобы добавить контекст, оберни её: `throw new ImportException("...", exception)` сохранит оригинал как `InnerException`.

### Фильтры исключений (when)

```csharp
catch (HttpRequestException exception) when (exception.StatusCode == HttpStatusCode.NotFound)
{
	return null;
}
```

Фильтр выполняется **до** раскрутки стека. Если он возвращает false, рантайм продолжает искать другой обработчик, как будто этого `catch` не существует. Преимущества: оригинальный стек остается нетронутым (лучше crash dumps), и ты избегаешь паттерна catch-and-rethrow. Известный трюк — логирование без перехвата:

```csharp
catch (Exception exception) when (logAndReturnFalse(exception))
{
	// никогда не выполняется
}
```

### Исключения как control flow

Исключения стоят дорого (захват stack trace, раскрутка) и скрывают нормальный control flow. Используй их для *исключительных* ситуаций, а не для ожидаемых результатов.

```csharp
// ПЛОХО: правило D8 в Smartcat, "exception as success indicator" (MAJOR)
public bool IsValidLanguage(string code)
{
	try
	{
		CultureInfo.GetCultureInfo(code);
		return true;
	}
	catch (CultureNotFoundException)
	{
		return false;
	}
}

// ХОРОШО: метод Try (или тип Result)
public bool TryGetProject(Guid id, [NotNullWhen(true)] out Project? project)
{
	return _projects.TryGetValue(id, out project);
}
```

Другие правила:

- Перехватывай самый специфичный тип, который можешь обработать. `catch (Exception)` — это нормально на границе (фильтр контроллера, фоновый цикл, обработчик сообщений), где ты логируешь и принимаешь решение.
- Не проглатывай `OperationCanceledException` как ошибку. Это нормальный результат отмены.
- Никогда не пиши `catch { }` с пустым телом.

### В Smartcat: исключения в обработчиках сообщений

В обработчиках Kafka тип исключения — это решение. Из `backend-modulehosting-events`: `ValidationException` логируется и пропускается, `TransientException` проходит через retry, а затем отправляется в DLQ (dead-letter queue: хранилище для сообщений, обработка которых упала), остальные исключения уходят в DLQ немедленно. Оборачивай ошибки в `EventHandlerException(responsibleTeams, e)`, чтобы алерт дошел до нужной команды. Смотри главу 07 (Domain events, паттерн outbox и Kafka).

---
## `IDisposable`, `using` и `IAsyncDisposable`

**Концепция.** GC освобождает память, а не другие ресурсы: файловые дескрипторы, сокеты, подключения к базе данных, lock-и. `IDisposable.Dispose` освобождает их *детерминированно* (в известный момент времени).

```csharp
// using declaration (C# 8): Dispose выполняется в конце области видимости
using var stream = File.OpenRead(path);
using var reader = new StreamReader(stream);
var content = await reader.ReadToEndAsync(cancellationToken);
```

`using` компилируется в `try/finally`, поэтому `Dispose` выполняется, даже если выброшено исключение.

Для ресурсов, чья очистка связана с I/O (сброс буфера в сеть, корректное закрытие подключения), реализуй `IAsyncDisposable` и используй `await using`:

```csharp
await using var writer = new BlobWriter(storage, fileId);
await writer.WriteAsync(chunk, cancellationToken);
// DisposeAsync сбрасывает данные и закрывает ресурс без блокировки thread-а
```

**Правило владения:** вызывай dispose для того, что создаешь сам; не делай этого для того, что передали тебе извне. Класс, который получает `HttpClient` или `Stream` через конструктор, обычно ими не владеет. В DI контейнер сам вызывает dispose для созданных им сервисов в конце их жизненного цикла (конец scope-а или остановка приложения).

**Частые ошибки:**

- Создавать `new HttpClient()` на каждый запрос и делать ему dispose. Сокеты остаются в состоянии `TIME_WAIT`, и у тебя могут закончиться порты. Используй `IHttpClientFactory` или один долгоживущий клиент (см. главу 05, ASP.NET Core).
- Возвращать stream изнутри блока `using`: вызывающий код получит уже закрытый (disposed) stream.
- Забывать, что `Dispose` должно быть безопасно вызывать больше одного раза.

### Паттерн Dispose и финализаторы

*Финализатор* (`~ClassName()`) выполняется в отдельном thread-е финализатора, когда GC понимает, что объект недостижим. Он нужен тебе **только** в том случае, если класс напрямую владеет неуправляемым ресурсом (сырым handle-ом). В современном коде вместо этого оборачивай handle в `SafeHandle`; тогда писать финализатор вообще не придется.

```csharp
public class NativeBuffer : IDisposable
{
	private IntPtr _buffer = Marshal.AllocHGlobal(_bufferSize);
	private bool _disposed;

	~NativeBuffer() => Dispose(disposing: false);

	public void Dispose()
	{
		Dispose(disposing: true);
		GC.SuppressFinalize(this);   // финализатору больше не нужно выполняться
	}

	protected virtual void Dispose(bool disposing)
	{
		if (_disposed)
			return;

		if (disposing)
		{
			// освобождаем управляемые ресурсы (другие поля IDisposable) здесь
		}

		Marshal.FreeHGlobal(_buffer);   // освобождаем неуправляемый ресурс в обоих сценариях
		_buffer = IntPtr.Zero;
		_disposed = true;
	}

	private const int _bufferSize = 4096;
}
```

Почему параметр `disposing` важен: при вызове из финализатора другие управляемые объекты могут быть уже финализированы, поэтому трогать их нельзя.

**Совет:** для `sealed` класса без неуправляемых ресурсов вполне достаточно обычного метода `Dispose()`, который делает dispose своим полям. Никакого финализатора и `Dispose(bool)`.

---

## Сборка мусора

**Концепция.** GC в .NET работает на основе поколений (*generational*), сжимает кучу (*compacting*) и отслеживает ссылки (*tracing*). Он начинает с корней или *roots* (статические поля, локальные переменные в thread stack-ах, регистры процессора, GC handle-ы) и помечает всё достижимое. Всё остальное — мусор.

| Область | Что туда попадает | Как собирается |
|---|---|---|
| Gen 0 | новые небольшие объекты | очень часто, дёшево |
| Gen 1 | пережившие gen 0, буфер | часто |
| Gen 2 | долгоживущие объекты | редко, дорого (full GC) |
| LOH (large object heap) | объекты от 85 000 байт и больше | вместе с gen 2; по умолчанию не сжимается |
| POH (pinned object heap, .NET 5+) | объекты, выделенные как pinned | вместе с gen 2 |

Идея поколений в том, что большинство объектов умирают молодыми. Сборка только gen 0 проходит быстро, потому что это поколение небольшое.

**Проблемы LOH:** большие массивы (например, `byte[]` для целого файла) попадают в LOH. Они собираются только в gen 2, а LOH по умолчанию не сжимается, поэтому он может фрагментироваться. Сервис, который считывает загруженные файлы в память целиком, создает нагрузку на LOH и вызывает full GC. Отдавай предпочтение стримингу и `ArrayPool<T>.Shared`.

**Режимы GC:**

- *Workstation* GC: для десктопных приложений, одна куча.
- *Server* GC: по одной куче на ядро, выше пропускная способность, больше памяти. ASP.NET Core использует его по умолчанию.
- *Background* (concurrent) GC: сборка gen 2 в основном происходит в фоне, пока thread-ы приложения продолжают работать.
- *DATAS* (dynamic adaptation to application sizes): включен по умолчанию с Server GC начиная с .NET 9; меняет количество куч в зависимости от нагрузки, что снижает потребление памяти в контейнерах.

**Финализаторы и GC:** объект с финализатором переживает как минимум одну лишнюю сборку мусора. GC помещает его в очередь, thread финализатора выполняет его, и только следующая сборка мусора освобождает память. Поэтому финализаторы заставляют объекты жить дольше и продвигают их в более старые поколения. Вот почему так важен `GC.SuppressFinalize` в `Dispose`.

**Частые ошибки:**

- Вызов `GC.Collect()` в production коде. Это почти всегда делает только хуже.
- Считать, что утечка памяти в .NET невозможна. Утечки — это ссылки, о которых ты забыл: статические коллекции, которые только растут, подписки на события, кэши без лимитов, захваченные замыкания.

**Совет:** на интервью связывай GC с дизайном: «Мы стримим файлы, а не загружаем их целиком в `byte[]`, потому что большие буферы попадают в LOH и вызывают сборки gen 2».

### В Smartcat: большие объемы данных

Правило `review-security` S22 подсвечивает раздачу или проксирование файлов, которые загружают всё тело в память (MAJOR, риск DoS и out-of-memory). `smartcat/.claude/rules/mongo.md` предупреждает о неограниченных массивах в документах Mongo. Оба случая — это тот же урок, что и LOH: ограничивай объем памяти на каждый запрос.

---

## `Span<T>` и `Memory<T>`

**Концепция.** `Span<T>` — это представление (view) непрерывного участка памяти: части массива, буфера `stackalloc`, нативной памяти или строки (`ReadOnlySpan<char>`). Взятие среза (slicing) от span не вызывает ни копирования, ни аллокации.

`Span<T>` — это `ref struct`: он может жить только на стеке. Поэтому он не может быть полем класса, не может быть упакован (boxed), не может быть захвачен лямбдой и не может пережить `await`.
`Memory<T>` — это heap-friendly версия: ты можешь хранить её в поле и передавать через асинхронный код, а затем вызывать `.Span`, когда нужно поработать с данными.

```csharp
public static bool TryParseSegmentKey(ReadOnlySpan<char> input, out int documentNumber, out int segmentNumber)
{
	documentNumber = 0;
	segmentNumber = 0;

	var separator = input.IndexOf(':');
	if (separator < 0)
		return false;

	return int.TryParse(input[..separator], out documentNumber)
		&& int.TryParse(input[(separator + 1)..], out segmentNumber);
}

// Никаких Substring, никаких аллокаций:
TryParseSegmentKey("12:345", out var document, out var segment);
```

```csharp
public async Task<int> CopyAsync(Stream source, Stream target, CancellationToken cancellationToken)
{
	var buffer = ArrayPool<byte>.Shared.Rent(_chunkSize);
	try
	{
		var total = 0;
		int read;
		while ((read = await source.ReadAsync(buffer.AsMemory(0, _chunkSize), cancellationToken)) > 0)
		{
			await target.WriteAsync(buffer.AsMemory(0, read), cancellationToken);
			total += read;
		}

		return total;
	}
	finally
	{
		ArrayPool<byte>.Shared.Return(buffer);
	}
}
```

Примечание: `Rent` может вернуть массив большего размера, чем запрашивалось, поэтому всегда используй ту длину, которую просил.

**Частая ошибка:** использовать `Span<T>` везде. Это инструмент для hot path-ов (парсеров, сериализаторов, буферов). В бизнес-коде читаемость важнее, чем избегание одной небольшой аллокации.

**Совет:** `stackalloc` отлично подходит для небольших, ограниченных размеров (например, до нескольких сотен байт). Слишком большой или контролируемый пользователем размер может вызвать `StackOverflowException`, которое ты не сможешь поймать.

---
## Pattern matching

**Концепция.** Pattern matching проверяет значение на соответствие форме и сразу же извлекает из него данные.

```csharp
public static string Describe(object value) => value switch
{
	null => "nothing",
	int count when count < 0 => "negative",
	int count => $"number {count}",
	string { Length: 0 } => "empty text",
	string text => $"text of {text.Length} chars",
	Project { Status: ProjectStatus.Completed } project => $"completed project {project.Name}",
	IEnumerable<int> numbers => $"{numbers.Count()} numbers",
	_ => "unknown",
};
```

| Шаблон | Пример | Версия |
|---|---|---|
| тип | `x is Project project` | C# 7 |
| константа / null | `x is null`, `x is not null` | C# 7 / 9 |
| свойство | `x is { Status: Active, Owner.Id: var ownerId }` | C# 8 / 10 |
| сравнение, логика | `x is > 0 and < 100` | C# 9 |
| позиционный | `point is (0, 0)` (использует `Deconstruct`) | C# 8 |
| список | `items is [var first, .., var last]` | C# 11 |

Почему `is null`, а не `== null`: `==` можно перегрузить; `is null` всегда проверяет ссылку.

**Совет:** выражение `switch` для `enum` выдает предупреждение компилятора, если значение не обработано
(если не добавить `_`). Для state machines намеренный пропуск `_` позволяет компилятору подсветить забытые
кейсы, когда кто-то добавляет новое значение в enum. При `TreatWarningsAsErrors` это ломает билд, что
тебе и нужно.

---

## Коллекции и их сложность

| Коллекция | Поиск | Добавление | Удаление | Примечания |
|---|---|---|---|---|
| `T[]` | O(1) по индексу | нет | нет | фиксированный размер |
| `List<T>` | O(1) по индексу, O(n) `Contains` | O(1) амортизированное | O(n) | удваивающийся массив |
| `LinkedList<T>` | O(n) | O(1) для известной ноды | O(1) для известной ноды | редко бывает правильным выбором |
| `Dictionary<K,V>` | O(1) в среднем | O(1) в среднем | O(1) | хеш-таблица, без гарантий порядка |
| `HashSet<T>` | O(1) в среднем | O(1) | O(1) | операции над множествами (set) |
| `SortedDictionary<K,V>` | O(log n) | O(log n) | O(log n) | красно-черное дерево, упорядоченная |
| `SortedList<K,V>` | O(log n) | O(n) | O(n) | два массива, меньше памяти |
| `Queue<T>`, `Stack<T>` | нет | O(1) | O(1) | |
| `PriorityQueue<T,P>` (.NET 6) | O(1) для peek | O(log n) | O(log n) | min-heap |
| `ImmutableList<T>` | O(log n) | O(log n) | O(log n) | сбалансированное дерево, шарит структуру |
| `ImmutableArray<T>` | O(1) | O(n), копирует | O(n) | быстрое чтение, дорогие изменения |
| `ImmutableDictionary<K,V>` | O(log n) | O(log n) | O(log n) | чтение медленнее, чем у `Dictionary` |
| `FrozenDictionary<K,V>` (.NET 8) | O(1), быстрее чем `Dictionary` | нет | нет | медленно создавать, read-only |
| `ConcurrentDictionary<K,V>` | O(1) | O(1) | O(1) | thread-safe, см. главу 04 |

Как выбирать:

- **Read-only данные, которые собираются один раз при старте** (маппинг расширений файлов на парсеры, таблицы кодов
  языков): `FrozenDictionary` / `FrozenSet`. При создании они делают дополнительный анализ ключей, чтобы ускорить
  чтение. Не собирай их на каждый запрос.
- **Данные, которые ты шаришь между thread-ами и заменяешь целиком** (снапшот конфигурации):
  immutable-коллекция; читающие никогда не увидят наполовину собранный state. Подменяй ссылку атомарно.
- **Данные, которые меняют многие thread-ы**: `ConcurrentDictionary` (глава 04, Multithreading).
- **Порядок важен, и ты часто вставляешь элементы в середину**: еще раз подумай над моделью данных, прежде чем
  брать `LinkedList<T>`.

```csharp
private static readonly FrozenDictionary<string, string> _parsersByExtension =
	new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
	{
		[".docx"] = "word",
		[".xlsx"] = "excel",
		[".pptx"] = "slides",
	}.ToFrozenDictionary(StringComparer.OrdinalIgnoreCase);
```

**Частые ошибки:**

- `list.Contains(x)` внутри цикла по другому списку: O(n x m). Сначала собери `HashSet`.
- Отдавать `List<T>` наружу из класса: вызывающий код может изменить твой внутренний state. Отдавай
  `IReadOnlyList<T>` или `IReadOnlyCollection<T>`.
- Думать, что `Dictionary` сохраняет порядок вставки. Часто так и кажется, пока ты не удалишь элемент.
- Забывать про capacity: `new List<T>(count)` и `new Dictionary<K,V>(count)` избегают переаллокаций, когда
  ты знаешь размер.

**Совет:** "Big-O" — это еще не всё. Полный проход по `List<T>` из 10 элементов часто быстрее, чем
поиск в `HashSet`, благодаря локальности памяти. Скажи это на собеседовании, а затем добавь, что будешь
измерять всё с помощью BenchmarkDotNet перед оптимизацией.

---

## В Smartcat: краткая сводка правил стиля для этой главы

| Тема | Правило | Источник |
|---|---|---|
| Модели Mongo | `required` + `init`; без публичных `set` (D16, MINOR) | `backend-smartcat-codestyle`, `review-dotnet-style` |
| NRT | `#nullable enable` в новых файлах монолита; project-wide в новых сервисах | `backend-smartcat-codestyle` |
| Warnings | `TreatWarningsAsErrors=true`; предупреждения nullable ломают билд | `Directory.Build.props` |
| Исключения | исключения — не индикатор успеха (D8, MAJOR); используй `TryX` или `Result<T>` | `review-dotnet-style` |
| Immutability через `await` | `sealed record` с методами `With*` (D6, MAJOR) | `review-dotnet-style` |
| LINQ | `Any(predicate)`, а не `Where().Any()` / `Count() > 0` (D9, NIT) | `review-dotnet-style` |
| Лямбды | осмысленные имена (`pc => pc.Amount`), `_` только если не используется | `backend-smartcat-codestyle` |
| Константы | никаких магических чисел; приватные константы `_camelCase` | `backend-smartcat-codestyle`, D1/D13 |
| Язык | монолит собирается с `LangVersion 14` на .NET 10 | `smartcat/Directory.Build.props` |

Нейминг приватных методов отличается в разных репо: гайд по стилю монолита использует `camelCase` для приватных
методов, тогда как `smartcat-ai-agents` следует своему `.editorconfig` (PascalCase, правило D20). Подстраивайся под
репо, в котором находишься. Глава 02 (Code style and naming the Smartcat way) покрывает это в деталях.

---
## Уголок собеседования

### Для собеседуемого

**1. В чем разница между value-типом и reference-типом?**
Хороший ответ включает:
- Value-типы хранят данные напрямую; assignment копирует данные. Reference-типы хранят ссылку;
  assignment копирует ссылку.
- Примеры каждого, включая то, что `string` — это reference-тип с поведением, похожим на value-тип.
- Следствие: изменения в копии struct не видны другим.

**2. Всегда ли struct живут в стеке?**
Хороший ответ включает:
- Нет. Значение живет там же, где живет его контейнер: поле struct в классе находится в куче; массивы
  struct находятся в куче; захваченные и асинхронные локальные переменные уходят в кучу; boxing отправляет в кучу.
- Расположение на стеке — это деталь реализации; контракт заключается в семантике копирования.
- Бонус: современный escape-анализ в JIT может помещать даже некоторые объекты на стек.

**3. Что такое boxing и как его избежать?**
Хороший ответ включает:
- Приведение value-типа к `object` или интерфейсу: аллокация в куче плюс копирование.
- Скрытые места: недженерик-коллекции, интерфейсные переменные, `string.Format`, ключи-struct без
  `IEquatable<T>`.
- Как исправить: дженерики с ограничениями (constraints), `IEquatable<T>`, `record struct`, интерполяция строк.

**4. Объясни контракт `GetHashCode`.**
Хороший ответ включает:
- Равные объекты должны иметь равные хэш-коды; обратное не обязательно.
- Хэш должен быть стабильным, пока объект используется как ключ; поэтому ключи должны быть иммутабельными.
- Что ломается при нарушении: потерянные элементы в `Dictionary` / `HashSet`.

**5. Что дает `record` и где он может преподнести сюрпризы?**
Хороший ответ включает:
- Равенство по значению, `with`, `ToString`, деконструкция; `record struct` для value-типов.
- Равенство и `with` поверхностные (shallow): свойства-коллекции сравниваются по ссылке.
- `EqualityContract`: разные типы во время выполнения не равны.

**6. В чем разница между `required` и non-nullable типом?**
Хороший ответ включает:
- `required` заставляет вызывающий код задавать поле при конструировании (проверка во время компиляции).
- Non-nullable — это обещание на основе flow-анализа, что значение не равно null.
- Они комбинируются: `required Guid? ProjectId` = должно быть задано, может быть null.

**7. Nullable reference-типы: от чего они защищают, а от чего нет?**
Хороший ответ включает:
- Только во время компиляции; никаких проверок в рантайме; десериализаторы и старые клиенты все еще могут передать null.
- `!` — это заявление без проверки; атрибуты вроде `[NotNullWhen(true)]` обучают компилятор.
- Все равно валидируй на границах.

**8. Объясни ковариантность и контравариантность на примере.**
Хороший ответ включает:
- `IEnumerable<out T>`: `IEnumerable<string>` как `IEnumerable<object>`.
- `Action<in T>`, `IComparer<in T>`: в обратном направлении.
- Только интерфейсы и делегаты, только reference-типы; `List<T>` инвариантен; массивы ковариантны
  и небезопасны.

**9. Почему этот цикл выводит 333?** (пример с замыканием в `for`)
Хороший ответ включает:
- Замыкания захватывают переменные, а не значения; одна `i` на весь цикл `for`.
- `foreach` создает новую переменную на каждую итерацию начиная с C# 5.
- Решается локальной копией; стоит упомянуть аллокацию и время жизни захваченных переменных.

**10. Что такое отложенное выполнение (deferred execution) и в чем риск?**
Хороший ответ включает:
- Запрос выполняется при перечислении, с текущими значениями захваченных переменных.
- Многократное перечисление повторяет работу и может дать разные результаты.
- Материализуй один раз (`ToList`), если нужно использовать результат несколько раз.

**11. `IEnumerable` против `IQueryable`?**
Хороший ответ включает:
- Делегаты против expression trees; в памяти против трансляции провайдером.
- Методы, которые не могут быть транслированы, вызывают исключения или оценку в памяти.
- Возврат `IEnumerable` из репозитория может перенести фильтрацию в память.

**12. `throw` против `throw ex`, и для чего нужны фильтры исключений?**
Хороший ответ включает:
- `throw` сохраняет stack trace; `throw ex` сбрасывает его; оборачивай внутренним исключением, чтобы добавить контекст.
- Фильтры `when` работают до разматывания стека; ложный фильтр работает так, будто блока catch не существует.
- Исключения нужны для исключительных ситуаций, а не для управления потоком выполнения.

**13. Когда нужен финализатор?**
Хороший ответ включает:
- Только когда класс напрямую владеет неуправляемым ресурсом; лучше использовать `SafeHandle`.
- Объекты с финализаторами переживают дополнительный цикл GC и продвигаются в следующие поколения.
- Паттерн Dispose: `Dispose(bool)`, `GC.SuppressFinalize`.

**14. Опиши .NET GC.**
Хороший ответ включает:
- Поколения 0/1/2, почему поколенческий подход работает, LOH от 85 000 байт, POH.
- Server против workstation, фоновый (background) GC; DATAS в свежих версиях.
- На практике: избегай больших буферов, используй стриминг и `ArrayPool`, утечки — это забытые ссылки.

**15. Что такое `Span<T>` и почему его нельзя использовать через `await`?**
Хороший ответ включает:
- `ref struct` представление над памятью; слайсинг без аллокаций.
- Только на стеке: никаких полей в классах, никакого boxing, никаких лямбд, нельзя через `await`.
- `Memory<T>` для асинхронности и хранения.

### Для собеседующего

**Что спрашивать.** Начни с одного конкретного фрагмента кода и попроси кандидата объяснить вывод. Это
проверяет модель, а не память. Отличные варианты для старта: цикл `for` с замыканием, мутабельный ключ в `HashSet`,
`record` со свойством `List`, сравнение `object == object` с двумя равными строками.

**Вопросы на глубину:**
- «Ты сказал, что struct живут на стеке. А где живет поле struct внутри класса? А локальная переменная в
  async-методе?»
- «Ты переопределил `Equals`. Что произойдет, если положить этот объект в `HashSet`, а затем поменять
  свойство?»
- «Этот репозиторий возвращает `IEnumerable<T>`. Где выполнится `.Where` вызывающего кода?»
- «Когда ты выберешь `FrozenDictionary` вместо `Dictionary`? В чем его цена?»
- «Почему объект с финализатором обходится GC дороже?»
- «`required` или конструктор? В чем компромиссы для сериализации и для вызывающего кода?»

**Зеленые флаги:**
- Отделяет контракт языка от реализации в рантайме.
- Приводит историю реального бага: «мы потеряли элементы в dictionary, потому что ключ изменился».
- Говорит о компромиссах (аллокация против читаемости, O-большое против локальности) и говорит «я бы измерил».
- Знает, где компилятор помогает (NRT, `required`, предупреждения о необработанных кейсах switch), а где нет.

**Красные флаги:**
- Уверен, но ошибается: «строки — это value-типы», «GC предотвращает все утечки памяти».
- Использует `!` или `catch {}`, чтобы проблемы исчезли.
- Не может объяснить, почему `GetHashCode` должен соответствовать `Equals`.
- Оптимизирует через `Span<T>` или struct везде без причины.

**Критерии оценки:**

| Сигнал | Junior | Mid | Senior | Staff |
|---|---|---|---|---|
| Модель памяти | «struct на стеке» | знает семантику копирования | знает про контейнеры, захваты, boxing | связывает это с ценой для GC и архитектурными решениями |
| Равенство | использует `==` | переопределяет `Equals` | полный контракт, иммутабельные ключи, поверхностное равенство `record` | задает правила для команды (`record` для DTO, анализаторы) |
| LINQ | использует его | знает про отложенное выполнение | многократное перечисление, трансляция `IQueryable` | проектирует API репозиториев для предотвращения неправильного использования |
| Ошибки и ресурсы | try/catch | `using`, `throw;` | фильтры, паттерн Dispose, async dispose | стратегия обработки ошибок на границах (HTTP, обработчики, tasks) |
| Производительность | ничего | знает `StringBuilder` | LOH, `ArrayPool`, аккуратное использование `Span` | измеряет, задает бюджеты, знает, когда не нужно оптимизировать |

---
## Упражнения

1. **Найди баг.** `HashSet<Customer>` теряет клиентов после обновления их email. `Customer` переопределяет `Equals` и `GetHashCode` с использованием `Email`. Объясни почему и исправь.
2. **Предскажи вывод.** Что выведет этот код и почему?
   ```csharp
   var numbers = new List<int> { 1, 2, 3 };
   var query = numbers.Select(number => number * 10);
   numbers.Add(4);
   Console.WriteLine(string.Join(",", query));
   ```
3. **Напиши код.** Реализуй `readonly record struct LanguagePairKey`, который сравнивает коды исходного языка и языка перевода без учета регистра. Убедись, что `GetHashCode` работает соответственно.
4. **Сделай ревью.** Коллега пишет `public string Name { get; set; } = null!;` в новой Mongo-модели в монолите. Что ты предложишь и почему?
5. **Объясни.** Сервис, который конвертирует загруженные документы, показывает большое количество gen 2 GC и память, которая никогда не освобождается. В коде есть `var bytes = await File.ReadAllBytesAsync(path)`. В чем вероятная причина и что бы ты изменил?
6. **Спроектируй.** У тебя есть мапа из 300 расширений файлов в имена процессоров, которая загружается один раз при старте и читается при каждом запросе из множества thread-ов. Какую коллекцию ты выберешь и почему не другие?

<details>
<summary>Ответы</summary>

1. Хэш-код зависит от изменяемого поля. После изменения объект остается в bucket'е для старого хэша, поэтому `Contains` и `Remove` ищут его не в том bucket'е. Исправление: используй неизменяемый идентификатор (`CustomerId`) для проверки равенства, либо удали элемент перед изменением и добавь его обратно после.
2. `10,20,30,40`. У `Select` отложенное выполнение; список перечисляется, когда запускается `string.Join`, уже после `Add`.
3. `record struct` генерирует проверку равенства, которая чувствительна к регистру для строк, поэтому тебе придется написать `Equals(LanguagePairKey other)` и `GetHashCode()` самостоятельно, используя `StringComparison.OrdinalIgnoreCase` и `StringComparer.OrdinalIgnoreCase.GetHashCode(...)` вместе с `HashCode.Combine`. Суть упражнения: сгенерированное равенство не всегда такое, как тебе нужно.
4. Используй `public required string Name { get; init; }` вместе с `[BsonElement("name"), BsonRequired]`. Конструкция `null!` скрывает от компилятора отсутствующее значение; `required` заставляет каждого создателя задавать его; `init` предотвращает последующие изменения (правило D16). Также убедись, что в файле есть `#nullable enable`.
5. `ReadAllBytesAsync` создает один большой `byte[]` на каждый файл; все, что весит 85 000 байт и больше, попадает в LOH, который собирается только с gen 2 GC и по умолчанию не компактится. Читай файл потоком по частям с использованием пула буферов (`ArrayPool<byte>`) и ограничивай потребление памяти на запрос.
6. `FrozenDictionary<string, string>` с `StringComparer.OrdinalIgnoreCase` в `static readonly` поле. Она предназначена только для чтения (thread-safe для чтения) и оптимизирована для поиска. `Dictionary` тоже работает для конкурентного чтения без записи, но читается медленнее. `ConcurrentDictionary` добавляет затраты на синхронизацию, которые тебе не нужны. У `ImmutableDictionary` чтение занимает O(log n).

</details>

---

## Итоги

- Значение живет там же, где живет его контейнер. «Структуры на стеке» — это упрощение, а не правило.
- Boxing — это скрытая аллокация: следи за переменными интерфейсов, параметрами типа `object` и ключами-структурами.
- Равные объекты должны иметь равные хэш-коды, а ключи не должны меняться. Record'ы помогают, но их равенство — поверхностное.
- `required` означает «обязательно должно быть задано», NRT означает «не null». Mongo-модели в Smartcat используют `required` + `init`.
- NRT работает только во время компиляции. Каждый `!` — это утверждение, которое заслуживает вопроса на ревью.
- Замыкания захватывают переменные, а не значения. `for` шарит одну переменную; `foreach` — нет.
- LINQ отложенный (deferred). Перечисляй один раз; знай, становится ли твоя лямбда делегатом или expression tree.
- `throw;` сохраняет stack trace. Исключения — это не способ вернуть `false`.
- Вызывай Dispose для того, чем владеешь. Финализаторы нужны только для сырых неуправляемых ресурсов, и лучше отдавать предпочтение `SafeHandle`.
- Большие буферы попадают в LOH. Используй стриминг, пулы и ограничивай потребление памяти на каждый запрос.

Колода Anki: anki/01-csharp-and-runtime.txt
