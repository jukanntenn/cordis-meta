# Cordis core → Python 移植纲要

> 依据 [cordiverse/cordis](https://github.com/cordiverse/cordis) 的发布版本 `v4.0.0-rc.16`（提交 `9aba57a`，2026-12-20），取 `packages/core` 和 `packages/logger` 的 `src/index.ts`。
> 本文规定移植的原则和验收标准。行为细节以源码和 `packages/core/tests`、`packages/logger/tests` 为准，不在这里展开。

## 目标

用 Python 重新实现 `packages/core` 和 `@cordisjs/logger` 的入口 `src/index.ts`。core 是插件框架的内核，提供插件的生命周期管理、依赖注入和事件总线。logger 原是 core 的一个源文件，上游在上次移植的 `60f62e3` 之后把它拆成了独立的包；这里随之改成一个组件，仍在同一个发行版里：裸的 `Context` 不带日志，`await ctx.use(LoggerService)` 之后才有 `std:logger`。

## 范围

- **做**：core 的八个源文件，约 3260 行；logger 包的 `src/index.ts`，约 400 行。
- **不做**：logger 之外的其余包，它们都是架在 core 之上的插件；逐行翻译；与 JS 版互相调用。

## 原则

1. **结构对应。** 模块、类、方法与源码一一对应，名称保留。这样源码、测试和上游的后续改动都能逐项对照。不为了“更 Pythonic”重组结构。

2. **行为一致，写法从俗。** 可观测的行为以 JS 版为准。实现这些行为所用的语言技巧换成 Python 的惯用写法，Proxy、原型链、Symbol 这类 JS 特有的机制不照搬。两种语言语义不同的地方（例如协程开始执行的时机），迁就 JS 版的行为。

3. **测试即规格。** `packages/core/tests` 和 `packages/logger/tests` 是行为的最终依据，翻译成 pytest 后全部通过才算完成。测试没有覆盖到的行为以源码为准，不自行发挥。发现 JS 版的缺陷时，先照原样移植，再登记为偏离。

## 约定

| 事项        | 约定                                                 |
| ----------- | ---------------------------------------------------- |
| 异步模型    | asyncio                                              |
| Python 版本 | 3.12 及以上                                          |
| 命名        | 保留原名，改为蛇形；本来就是小写单词的不变           |
| 包名        | PyPI 包名 `cordis-meta`，导入写 `import cordis`    |
| 取服务      | `ctx.database` 和 `ctx.get('database')` 两种写法并存 |

## 技术栈

项目本身除 `typing_extensions` 外 0 依赖，其余只用标准库。上游类型里有类型参数默认值（如 `Service<out T = never>`）、类型守卫（如 `value is Context`）、`deprecated` 标记和只读的 `TypedDict` 键（`ReadOnly`）；对应的 TypeVar 默认值、`TypeIs`、`deprecated`、`ReadOnly` 到 Python 3.13 才进标准库，`typing_extensions` 让它们在 3.12 上同样可用。

其余工具只用于开发，写进 `[dependency-groups]` 的 `dev` 组；具体版本由 `uv.lock` 锁定，本文不列。包里附带 `py.typed` 标记。

| 事项          | 工具                                  | 用途                                                                                   |
| ------------- | ------------------------------------- | -------------------------------------------------------------------------------------- |
| 包管理        | uv                                    | 管理 Python 版本和虚拟环境，`uv run` 运行命令                                          |
| 构建          | `uv_build`                            | 生成 sdist 和 wheel；版本上限跟着 uv 的小版本升，工作流里 setup-uv 的 `version` 一并改 |
| Lint 与格式化 | ruff                                  | `ruff check` 和 `ruff format`                                                          |
| 类型检查      | ty                                    | 尚在 beta，升级版本后诊断可能变化                                                      |
| 测试          | pytest、pytest-asyncio、looptime      | pytest-asyncio 负责协程用例；looptime 提供假定时器，对应上游的 `withTimers`            |
| 覆盖率        | pytest-cov、coverage                  | 分支覆盖                                                                               |
| Git 钩子      | prek                                  | 提交前跑 ruff、ty、`uv lock`，以及内置的行尾空白、文件末尾换行等检查                   |
| CI            | GitHub Actions、setup-uv              | 在 Linux、macOS、Windows 上测 Python 3.12 及以上                                       |
| 工作流检查    | zizmor、actionlint                    | 检查 Actions 工作流的安全和语法                                                        |
| 依赖审计      | uv                                    | `uv audit` 审计开发依赖的已知漏洞；预览功能                                            |
| 依赖更新      | Dependabot                            | 更新开发依赖和 Actions 的版本                                                          |
| 变更日志      | Keep a Changelog                      | 手工维护 `CHANGELOG.md`，不用工具生成                                                  |
| 版本与发布    | uv                                    | `uv version` 升版本号，`uv build` 打包，`uv publish` 走 Trusted Publishing 发布到 PyPI |

## 参考资料

上游 cordis、技术栈里的开源库，以及 Python、JavaScript、TypeScript 的官方文档仓库，都克隆在 `.local/contexts` 下，目录按 `所有者/仓库名` 排列。

移植必须参考 `.local/contexts` 下各个开源库的官方文档或实现。`.local/contexts` 是如何正确使用这些库、如何遵循最佳实践的唯一权威来源，不可依赖自己的经验和训练数据，因为外部世界在不断变化，记忆和经验都会过时。

## 验收

- `packages/core/tests` 的 17 个文件、349 个用例和 `packages/logger/tests` 的 1 个文件、29 个用例，翻译成 pytest 后全部通过。Python 侧共 374 个（fiber.spec 的两组 `thrown` 各由 7 个取值译为 5 个，见偏离记录 4）。
- 与 JS 版行为的任何有意差异，都登记在下面的偏离记录里并写明理由。没有登记的差异按缺陷处理。

## JS → Python 对照表

### 语言机制

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| Proxy：`ServiceRegistry._handler`（属性访问守卫） | reflect.ts:178-246 | `Context` 的 `__getattribute__` / `__setattr__` / `__contains__`（`_get` / `_access` / `_set`） | `cordis.context` | 已验证 | test_reflect.py、test_shadow.py |
| Proxy：`createTraceable`（服务视图） | utils.ts:197-252 | `Traceable`（属性转发视图，`_get` / `_set`） | `cordis.utils` | 已验证 | test_shadow.py、test_service.py |
| Proxy：`withProps` / `withProp` / `createShadow` | utils.ts:148-183 | `Overlay` / `with_prop` / `Traceable._create_shadow` | `cordis.utils` | 已验证 | test_service.py、test_invoke.py |
| Proxy：`createShadowMethod`（方法调用的 `this`） | utils.ts:186-194 | `ShadowMethod` | `cordis.utils` | 已验证 | test_service.py、test_shadow.py |
| Proxy：`NamespaceHandler`（命名空间） | reflect.ts:45-63 | `Namespace` | `cordis.reflect` | 已验证 | test_std.py |
| Proxy：`ServiceRegistry._bind`（调用、构造时追踪 `this` 与实参） | reflect.ts:489-498 | `Bound`（调用即构造，`this` 与实参照常追踪） | `cordis.reflect` | 已验证 | test_events.py、test_shadow.py |
| 原型链（`Object.create` + `getPrototypeOf` 遍历） | — | `ChainMap` 分层（`Context.extend`、隔离表、拦截表）与 `Overlay` | `cordis.context`、`cordis.utils` | 已验证 | test_isolate.py、test_invoke.py、test_intercept.py |
| `Symbol.for('cordis.*')` 协议键 | utils.ts:65-93 | 属性名约定：`_isolate` / `_intercept` / `_shadow` / `_root` / `_filter`，三个服务 `_events` / `_services` / `_components`；`symbols.invoke` → `__call__`；`init` / `check` / `tracker` / `filter` / `caller` / `original` 保留原名；`initHooks` → `init_hooks()`，`decorator` → 函数上的 `_inject` | `cordis.utils`、`cordis.context`（模块 docstring） | 已验证 | 全部 374 用例 |
| `isSpecialProperty`（符号、保留字、数字串、`_` 开头的属性不经访问检查） | reflect.ts:29-43 | 同名函数（下划线开头即“内部”）。三个服务像字符串属性那样被追踪，其余下划线属性像符号一样原样返回 | `cordis.reflect`、`cordis.context` | 已验证 | test_shadow.py、test_std.py、test_events.py |
| 函数忽略多出的实参 | — | `call()` / `apply_hook()`（按形参个数截断，`max_arity`） | `cordis.utils`、`cordis.events` | 已验证 | test_events.py、test_config.py |
| 调用 async 函数立即执行到首个挂起点 | — | `asyncio.eager_task_factory`（`eager` / `ensure_task`） | `cordis.utils` | 已验证 | test_fiber.py、test_config.py |
| `await` 恒让出一个微任务（即使已 settle） | — | `settle()`（已完成的 Future 再 `sleep(0)`） | `cordis.utils` | 已验证 | test_fiber.py、test_effect.py |
| `Promise` / `Promise.resolve` / `Promise.reject` / `then` / `Promise.allSettled` | — | `asyncio.Future` / `promise`、`resolved` / `reject`、`rejected` / `then` / `gather(return_exceptions=True)` | `cordis.utils`、`cordis.fiber` | 已验证 | test_events.py、test_service_dispose.py、test_task.py |
| `Promise.withResolvers<void>()` | fiber.ts:656、809 等 | `asyncio.Future` 配 `resolve()` / `reject()`（`cordis.utils`）；测试里是 `Deferred` | `cordis.utils`、`tests/utils.py` | 已验证 | test_config.py、test_fiber.py、test_service_dispose.py |
| `PromiseLike<T>`（`await fiber` 解析为类组件实例或 `undefined`；`fiber.then()`；可 thenable 的实例原样交给 `onFulfilled`） | fiber.ts:15-17、254、545-561 | `Fiber.__await__` / `Fiber.then`（`is_awaitable` 循环即 Promise 的解包） | `cordis.fiber` | 已验证 | test_fiber.py::TestAwaitFiber、TestFiberThen |
| `promise.catch(…)`（丢弃的失败不算 unhandled rejection） | fiber.ts:86 | `mark_handled` | `cordis.utils` | 已验证 | test_fiber.py、test_config.py |
| `.then(…, …).catch(…).finally(…)`（更新链的收尾） | fiber.ts:823-835 | `on_settled(task, …)`，`catch` / `finally` 写在回调里 | `cordis.utils`、`cordis.fiber` | 已验证 | test_config.py |
| `void` 或 `Promise<void>`（disposer、`drain` 的返回值） | fiber.ts:15-19、202-244、1006 | `invoke()`（有东西可等才是 Future）+ `settled()`（`None` 换成已完成的 Future） | `cordis.fiber` | 已验证 | test_effect.py、test_service_dispose.py |
| `AsyncDisposable`（既可调用又可 await 的函数） | fiber.ts:15-17、1066-1071 | `AsyncDisposable`（`__call__` 回收；`__await__` 等 setup 结束并得到共享同一次回收的句柄） | `cordis.fiber` | 已验证 | test_effect.py |
| `catch (error)`（JS 什么都能抛） | — | `except BaseException`，遇 `SIGNALS`（`CancelledError` / `GeneratorExit` / `KeyboardInterrupt` / `SystemExit`）原样抛出 | `cordis.utils`、全框架 | 偏离 | 偏离记录 5 |
| 事件循环之外得到的 `Promise.resolve(value)` | — | `completed` / `Fulfilled`（不依赖事件循环的 awaitable） | `cordis.utils` | 已实现 | `fiber.settled()` 在事件循环外的回落。JS 没有“事件循环外”的状态，上游没有也不可能有这个场景的用例 |
| `AggregateError` | events.ts:6-10 | `BaseExceptionGroup`（成员全是 `Exception` 时即 `ExceptionGroup`） | `cordis.events` | 已验证 | test_events.py、test_logger.py |
| `SuppressedError`（Node 22.4+ 原生） | utils.ts:327-364 | `SuppressedError`（`Exception` 子类，属性 `error` / `suppressed`） | `cordis.utils` | 已验证 | test_effect.py、test_logger.py |
| `AbortController` / `AbortSignal` / `AbortError`（Web API） | fiber.ts:298、768-773、1180-1183 | 同名类（按 MDN 实现的最小子集）。监听器的异常作为未捕获上报给事件循环，不传给 `abort()` 的调用方，其后的监听器照常运行 | `cordis.utils` | 已验证 | test_task.py；监听器抛错无上游用例 |
| `Error.cause` / `AggregateError.errors` / `SuppressedError.{error, suppressed}`（`expandError` 按原型链上的类名识别） | logger.ts:116-154 | `__cause__` / `exceptions` / `.error`、`.suppressed`（`expand_error` 按 MRO 识别 `BaseExceptionGroup` 与 `SuppressedError`） | `cordis.logger` | 已验证 | test_logger.py |
| `instanceof Error` | logger.ts:118 | `isinstance(value, BaseException)` | `cordis.logger` | 已验证 | test_logger.py、test_fiber.py（thrown） |
| `error.stack \|\| error.message`（日志里错误的文本） | logger.ts:189-190 | `traceback.format_exception` | `cordis.logger` | 已实现 | test_logger.py 比较的是记录下来的错误对象，不是文本 |
| `WeakMap<Exporter, …>`、`WeakMap<Disposable, EffectNode>`、`WeakRef<Fiber>` | logger.ts:46、344；fiber.ts:297 | `weakref.WeakKeyDictionary`、`weakref.ref` | `cordis.logger`、`cordis.fiber` | 已验证 | test_logger.py（`message.fiber()`）、test_effect.py |
| `Map` / `Set`（保持插入顺序） | — | `dict`（键即成员，同样保持插入顺序） | `cordis.fiber`、`cordis.component`、`cordis.logger` | 已验证 | test_component.py、test_effect.py |
| `process.on('unhandledRejection', …)` | — | `loop.set_exception_handler`，检查前 `gc.collect()`（拒绝的 Future 要到回收时才上报） | `tests/utils.py`（`Unhandled`） | 已验证 | test_events.py、test_logger.py |
| `Object.create(null)`（无原型字典，防 `__proto__` 等撞名） | — | `dict`（Python 无对象原型，同名事件天然安全） | `cordis.events` 等 | 已验证 | test_events.py（prototype property names） |
| `typeof`（错误文案） | component.ts:317、321 | `js_typeof` | `cordis.component` | 已实现 | test_component.py 只断言消息的前半句 |
| `JSON.stringify(value, replacer)`（日志 `o` / `O` 格式） | logger.ts:63-74 | `_stringify`（环引用输出 `[Circular]`，访问抛错的属性不致失败） | `cordis.logger` | 已验证 | test_logger.py::TestFormat |
| `JSON.stringify(name)`（effect 标签） | events.ts:358；reflect.ts:376、429、481 | `json.dumps` | `cordis.events`、`cordis.reflect` | 已验证 | test_effect.py、test_events.py（`ctx.on("custom-event")` 标签） |
| `String(value)` / `Number(value)` / `Math.trunc`（日志格式化） | logger.ts:78-99、163 | `to_string` / `to_number` / `math.trunc` | `cordis.utils`、`cordis.logger` | 已验证 | test_logger.py::TestFormat |
| `Symbol`（非字符串事件名） | — | 任意可哈希键；测试以 `enum` 成员代之（并按原始值处理，不当 `thisArg`） | `cordis.utils`（`is_object`）、`tests/utils.py` | 已验证 | test_events.py（symbol event names） |
| 装饰器（TC39 class & method decorators + `addInitializer`） | component.ts:25-48 | `Inject`：类装饰器；方法装饰器把依赖记在函数的 `_inject` 上，由 `init_hooks()` 在实例构造时展开 | `cordis.component` | 已验证 | test_decorator.py |
| `Service<out T = never>`（类型参数默认值） | service.ts:7 | `Service[T]`，`typing_extensions.TypeVar(default=Never, covariant=True)` | `cordis.service` | 已实现 | |
| `Fiber<T = unknown>`（类组件的 fiber 解析为实例） | fiber.ts:254 | `Fiber[T]`（`T` 协变，快照 `TypedDict` 的键为 `ReadOnly`）；`use()` / `plugin()` 以 `@overload` 区分类组件与其它组件 | `cordis.fiber`、`cordis.component` | 已验证 | test_fiber.py::TestAwaitFiber |
| `defineError`（`FiberError.is` 等，跨副本识别） | fiber.ts:90-97；utils.ts:7-53 | `is_`（`isinstance`） | `cordis.fiber`、`cordis.utils` | 已验证 | test_fiber.py、test_config.py |
| Standard Schema V1（`schema['~standard'].validate`） | fiber.ts:885-893 | `StandardSchemaV1` / `StandardSchemaProps` / `StandardSchemaResult` / `Issue`（`TypedDict`）；校验结果可以是 awaitable | `cordis.utils`、`cordis.fiber` | 已验证 | test_config.py |
| `declare module` 接口合并（`Context` 上的方法签名） | events.ts:16-79 等 | 方法直接定义在 `Context` / 服务类上，或由 `ServiceRegistry.mixin`、`EventEmitter.mixin` 挂上；`thisArg` 语义改为监听器首参（`cordis.events` 模块 docstring 载明各事件签名） | `cordis.context`、`cordis.events` | 已验证 | test_events.py、test_config.py |
| 静态成员（`static inject` / `Config` / `name` / `provide`） | component.ts:95-102；service.ts:9-45 | 类属性 | 各组件类 | 已验证 | test_service.py、test_intercept.py |
| `handleError` / `composeError` / `formatError` / `buildStack`（长堆栈拼接） | utils.ts:270-325、367-370 | — | — | 不需要 | Python 异常自带完整 traceback；JS 机制为弥补 async 栈断裂，测试改为校验 traceback 帧（test_reflect.py::test_access_error） |

### context.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `Namespace<C, N>` | context.ts:12-14 | 纯类型；运行期由 `ServiceRegistry.namespace` 的访问器提供 | — | 不需要 | TS 类型体操，无运行期行为 |
| `interface Context`（`root` / `isolate` / `intercept` / `events` / `services` / `components` / `std`） | context.ts:16-41 | `Context.__init__` 装配 `_root` / `_isolate` / `_intercept` / `fiber` / `_services` / `_components` / `_events`；`std` 是 `namespace("std")` 立的访问器 | `cordis.context` | 已验证 | test_component.py、test_std.py |
| `Context.root/filter/isolate/intercept/events/services/components` 静态量 | context.ts:49-75 | 属性名约定 `_root` / `_filter` / `_isolate` / `_intercept` / `_events` / `_services` / `_components`（下划线即“内部”） | `cordis.context` | 已验证 | test_isolate.py、test_events.py |
| `Context.is` + static block（`Symbol.toPrimitive`、原型标记） | context.ts:78-85 | `Context.is_`（`isinstance`） | `cordis.context` | 已验证 | test_reflect.py |
| `Context` 构造器（自代理、fiber、三个服务、`std` 命名空间、清空根 disposables） | context.ts:88-100 | `Context.__init__` | `cordis.context` | 已验证 | test_component.py、test_std.py |
| `[Symbol.for('nodejs.util.inspect.custom')]` | context.ts:103-105 | `__repr__`（`Context <name>`） | `cordis.context` | 已验证 | test_component.py |
| `extend(meta)` | context.ts:111-119 | `Context.extend` | `cordis.context` | 偏离 | 偏离记录 2 |
| `isolate(name, label)` | context.ts:127-131 | `Context.isolate`（默认标签 `object()`） | `cordis.context` | 已验证 | test_isolate.py |
| `intercept(name, config)` | context.ts:137-144 | `Context.intercept` | `cordis.context` | 已验证 | test_intercept.py |

### events.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `aggregate`（把各监听器的失败一并抛出） | events.ts:6-10 | `_aggregate`（`BaseExceptionGroup`） | `cordis.events` | 已验证 | test_events.py（emit / emit_async） |
| `declare module` 上的全局事件方法（`ctx.on` 等，deprecated） | events.ts:16-79 | `ServiceRegistry.__init__` 的 `mixin("_events", […])`：`ctx.on` / `once` / `emit` / `parallel` / `bail` / `serial` / `waterfall` 转发到 `ctx._events` | `cordis.reflect` | 已验证 | test_events.py |
| `EventOptions`（`prepend` / `global`） | events.ts:85-94 | `EventOptions`（`global` → `global_`） | `cordis.events` | 已验证 | test_events.py |
| `Hook` | events.ts:96-100 | `Hook`（另有 `arity`：监听器声明的参数个数，多出的实参不传） | `cordis.events` | 已验证 | test_events.py |
| `EventEmitter.Method` / `EventEmitter.Options`（`label` / `register`） | events.ts:102-126 | `EventEmitterMethod` / `EventEmitterOptions` | `cordis.events` | 已验证 | test_events.py::TestEventEmitter、test_effect.py（label） |
| 构造器（`tracker`、use site） | events.ts:142-153 | `EventEmitter.__init__`（`get_use_site`） | `cordis.events` | 已验证 | test_events.py::TestEventEmitter |
| `mixin`（在宿主原型上定义转发方法，重复定义即抛错） | events.ts:161-169 | `EventEmitter.mixin` + `_forward` | `cordis.events` | 已验证 | test_events.py::TestEventEmitter |
| `_resolve`（`thisArg` 识别、过滤器） | events.ts:171-178 | `_resolve`（`apply_hook` 把 `thisArg` 放到首参） | `cordis.events` | 已验证 | test_events.py |
| `emit`（逐监听器隔离同步失败；异步失败交由注册它的 ctx 记录） | events.ts:189-204 | `emit` | `cordis.events` | 已验证 | test_events.py、test_fiber.py |
| `emitAsync` | events.ts:215-222 | `emit_async` | `cordis.events` | 已验证 | test_events.py |
| `bail`（非 nullish 返回值即短路） | events.ts:232-239 | `bail` | `cordis.events` | 已验证 | test_events.py |
| `bailAsync` | events.ts:249-256 | `bail_async` | `cordis.events` | 已验证 | test_events.py |
| `cascade`（`next()` 一次性防护） | events.ts:267-284 | `cascade` | `cordis.events` | 已验证 | test_events.py、test_config.py（`update` 事件） |
| `parallel` / `serial` / `waterfall`（deprecated，转调） | events.ts:296-326 | 同名方法（`@deprecated`） | `cordis.events` | 已验证 | test_events.py |
| `_register` / `_unregister`（空桶即删） | events.ts:328-348 | `_register` / `_unregister` | `cordis.events` | 已验证 | test_events.py |
| `on`（`assertLive`、监听器 `bind`、effect 标签、`register` 拦截） | events.ts:355-362 | `on` | `cordis.events` | 已验证 | test_events.py、test_effect.py |
| `once`（注册期间即被调用则立即注销） | events.ts:369-382 | `once` | `cordis.events` | 已验证 | test_events.py |
| `forwarded` / `forwardInternal`（7 个 deprecated 的 `internal/*` 事件转发到真正派发的宿主） | events.ts:385-403 | `FORWARDED` / `forward_internal` | `cordis.events` | 已验证 | test_events.py::TestEventEmitter |
| `interface Events`（deprecated 的内部事件签名） | events.ts:405-455 | 事件名不变；`thisArg` → 首参；签名见 `cordis.events` 模块 docstring | `cordis.events` | 已验证 | 全部 374 用例 |

### fiber.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `AsyncDisposable` / `Disposable` / `Effect` 类型 | fiber.ts:15-31 | 同名类型别名（PEP 695）；`AsyncDisposable` 是类，见“语言机制” | `cordis.fiber` | 已验证 | test_effect.py |
| `EffectMetadata` / `EffectNode` / `EffectRunner` | fiber.ts:34-52 | 同名 dataclass（`EffectRunner` 无 `getStack`） | `cordis.fiber` | 已验证 | test_effect.py |
| `FiberState`（含 `VALIDATING`） | fiber.ts:54-71 | `FiberState`（`enum.Enum`，值同名） | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberLifecycleStates |
| `Validation` / `Update` / `createUpdate` | fiber.ts:73-87 | `Validation` / `Update` / `_create_update`（`mark_handled`） | `cordis.fiber` | 已验证 | test_config.py |
| `FiberError`（`NOT_LIVE` / `DISPOSED` / `PENDING`，`missing`） | fiber.ts:104-133 | `FiberError`（`Code` 内嵌 `enum`，`messages`） | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberErrors、TestAwaitFiber |
| `UpdateSupersededError` | fiber.ts:140-148 | `UpdateSupersededError` | `cordis.fiber` | 已验证 | test_config.py::TestFiberConcurrentUpdates |
| `Fiber.Events`（`update` 级联）/ `Fiber.Options` / `Settled` / `Inertial` / `Snapshot` | fiber.ts:150-200 | `Fiber.on('update')`（类 docstring 载明签名）；`FiberOptions`（回调以 fiber 为首参，无 `getStack`）；`PendingSnapshot` 等 8 个 `TypedDict` 与 `FiberSettled` / `FiberInertial` / `FiberSnapshot` | `cordis.fiber` | 已验证 | test_config.py、test_fiber.py::TestFiberSnapshot |
| `drain`（LIFO；失败逐个汇成 `SuppressedError` 链） | fiber.ts:202-244 | `drain` + `drain_async` | `cordis.fiber` | 已验证 | test_effect.py |
| `Fiber` 构造器（root / 组件两分支；`ctx.use()` effect 与 `dispose_use`） | fiber.ts:254-416 | `Fiber.__init__`（根 fiber 的 `dispose` 返回可多次 await 的 Future） | `cordis.fiber` | 已验证 | test_component.py、test_fiber.py、test_service_dispose.py |
| `config` getter / setter（原始配置，赋值不触发校验） | fiber.ts:307-313 | `config` property | `cordis.fiber` | 已验证 | test_config.py |
| `name` getter（向根回溯） | fiber.ts:423-430 | `name` property | `cordis.fiber` | 已验证 | test_component.py（context inspect）、test_logger.py |
| `inject` / `state` getter | fiber.ts:437-447 | 同名 property | `cordis.fiber` | 已验证 | test_fiber.py |
| `snapshot` | fiber.ts:463-475 | `snapshot` property | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberSnapshot |
| `inertia` | fiber.ts:482-484 | `inertia` property（`Future` 或 `None`） | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberSnapshot |
| `isLive` / `isReady` / `isDisposed` | fiber.ts:491-509 | `is_live` / `is_ready` / `is_disposed` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberLifecycleStates |
| `assertLive` | fiber.ts:515-518 | `assert_live` | `cordis.fiber` | 已验证 | test_fiber.py、test_replace.py |
| `settle()` | fiber.ts:527-532 | `settle()`（协程） | `cordis.fiber` | 已验证 | test_fiber.py、test_config.py |
| `then` | fiber.ts:545-561 | `then(on_fulfilled, on_rejected)` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberThen |
| `restart`（同步） | fiber.ts:568-575 | `restart` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberRestart、test_service.py |
| `update`（更新先入队、被接受时才 resolve） | fiber.ts:587-598 | `update` | `cordis.fiber` | 已验证 | test_config.py |
| `setInject` | fiber.ts:610-614 | `set_inject` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberSetInject |
| `_replace` | fiber.ts:617-633 | `_replace` | `cordis.fiber` | 已验证 | test_replace.py |
| `_bump` / `_advance` / `_enterValidating` / `_settle` | fiber.ts:636-665 | `_bump` / `_advance` / `_enter_validating` / `_settle` | `cordis.fiber` | 已验证 | test_config.py::TestFiberValidationAndSettlement |
| `_advanceActive` / `_advanceInactive` | fiber.ts:668-707 | `_advance_active` / `_advance_inactive` | `cordis.fiber` | 已验证 | test_fiber.py、test_config.py |
| `_updateState`（发布 `status` 事件；就绪性变化时通知服务） | fiber.ts:709-725 | `_update_state` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberRegistration、test_service.py |
| `_getFailure` / `_getState` | fiber.ts:727-737 | `_get_failure` / `_get_state` | `cordis.fiber` | 已验证 | test_fiber.py（状态转移） |
| `_load`（组件的产物收进 `apply` 效果） | fiber.ts:739-761 | `_load` | `cordis.fiber` | 已验证 | test_effect.py、test_fiber.py |
| `_unload`（abort、等 dependents、等任务、并发回收；各失败只记录） | fiber.ts:763-803 | `_unload` + `_dispose_fiber` | `cordis.fiber` | 已验证 | test_service_dispose.py、test_task.py、test_effect.py |
| `_update`（`update` 级联，默认尾重启执行） | fiber.ts:806-836 | `_update` | `cordis.fiber` | 已验证 | test_config.py |
| `_acceptUpdate`（最新者胜，其余 `UpdateSupersededError`） | fiber.ts:839-851 | `_accept_update` | `cordis.fiber` | 已验证 | test_config.py::TestFiberConcurrentUpdates |
| `_validateConfig` / `_validateUpdate` / `_validateRaw`（Standard Schema V1、自定义校验器） | fiber.ts:853-900 | `_validate_config` / `_validate_update` / `_validate_raw` | `cordis.fiber` | 已验证 | test_config.py::TestFiberConfigValidation |
| `_setInject` / `_notify` / `_stage` / `_resolveImpl` / `_committable` / `_commit`（staged / committed 两个视图） | fiber.ts:902-981 | `_set_inject` / `_notify` / `_stage` / `_resolve_impl` / `_committable` / `_commit` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberSetInject、test_service_dispose.py |
| `effect`（setup 失败即回滚；返回的与 await 到的 disposer 共享回收） | fiber.ts:1002-1076 | `effect` + `AsyncDisposable` | `cordis.fiber` | 已验证 | test_effect.py |
| `leak` | fiber.ts:1085-1088 | `leak` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberLeak、test_effect.py |
| `getEffects` | fiber.ts:1095-1109 | `get_effects` + `_collect_metadata` | `cordis.fiber` | 已验证 | test_effect.py |
| `_execute`（函数 / 可空 / Promise / 同步迭代器 / 异步迭代器） | fiber.ts:1111-1161 | `_execute` + `consume_async`（`finally` 关闭过期迭代器） | `cordis.fiber` | 已验证 | test_effect.py |
| `_registerEffect` / `_collect` | fiber.ts:1163-1173 | `_register_effect` / `_collect` | `cordis.fiber` | 已验证 | test_effect.py |
| `signal` | fiber.ts:1180-1183 | `signal` property | `cordis.fiber` | 已验证 | test_task.py |
| `task` | fiber.ts:1191-1197 | `task` | `cordis.fiber` | 已验证 | test_task.py |
| `_callback` / `_reportError`（交组件注册表派发 `error` 事件） | fiber.ts:1200-1211 | `_callback` / `_report_error` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberDispose、test_config.py |

### index.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `export *`（七个模块） | index.ts:1-7 | `from .… import …` + `__all__`（73 个名字） | `cordis/__init__.py` | 已验证 | 全部 374 用例经 `import cordis` 导入 |

### packages/logger/src/index.ts

上游的 logger 是独立的包 `@cordisjs/logger`，不经 `cordis` 入口导出；这里它在同一个发行版里，名字也从 `cordis` 导出。下表的位置列写作 `index.ts`。

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `LoggerType` / `LoggerMethod` / `Formatter` | index.ts:18-22 | 同名类型别名 | `cordis.logger` | 已实现 | |
| `LoggerLevel`（`const enum`） | index.ts:25-30 | `LoggerLevel`（`IntEnum`） | `cordis.logger` | 已验证 | test_logger.py |
| `Message` / `Exporter` | index.ts:32-60 | 同名 dataclass（`Message.fiber` 是 `weakref.ref` 或 `None`） | `cordis.logger` | 已验证 | test_logger.py |
| `declare module`（`std:logger`） | index.ts:4-12 | `Service(ctx, 'std:logger')`；取用写 `ctx.get('std:logger')` | `cordis.logger` | 已验证 | test_logger.py |
| `stringify`（环引用输出 `[Circular]`） | index.ts:63-74 | `_stringify` + `_stringify_object` | `cordis.logger` | 已验证 | test_logger.py::TestFormat |
| `safeFormat`（格式化抛错时回落为 `[unformattable]` 或原值） | index.ts:78-88 | `_safe_format` | `cordis.logger` | 已验证 | test_logger.py::TestFormat |
| `defaultFormatters` / `Logger.format` | index.ts:91-102、187-222 | `_default_formatters` / `Logger.format`（`%s %d %i %f %o %O %c %C`） | `cordis.logger` | 已验证 | test_logger.py::TestFormat |
| `LoggerOptions` | index.ts:104-111 | `LoggerOptions` | `cordis.logger` | 已验证 | test_logger.py（intercept name） |
| `expandError`（`cause` 链、聚合成员、`SuppressedError`、同一错误只记一次） | index.ts:116-154 | `expand_error` | `cordis.logger` | 已验证 | test_logger.py |
| `Logger.color` / `Logger.code` | index.ts:162-179 | 同名静态方法（int32 哈希一致） | `cordis.logger` | 已实现 | 颜色输出未被上游测试断言 |
| `Logger` 构造器与 `_method`（单个参数交给 `expandError` 决定） | index.ts:224-243 | `Logger.__init__` / `_method` | `cordis.logger` | 已验证 | test_logger.py |
| `_dispatch`（exporter 失败互不影响；连续失败按 `sn` 只报告一次） | index.ts:247-293 | `_dispatch` | `cordis.logger` | 已验证 | test_logger.py::TestExporterFailures |
| `_report` | index.ts:295-300 | `_report` | `cordis.logger` | 已验证 | test_logger.py |
| `c16` / `c256` | index.ts:304-312 | `_c16` / `_c256` | `cordis.logger` | 已实现 | |
| `LoggerService.Intercept` | index.ts:314-321 | `Intercept`（`TypedDict`） | `cordis.logger` | 已验证 | test_logger.py |
| `LoggerService` 构造器（`bufferSize` / `buffer` / `exporters` / `_states`、默认 exporter、监听注册表的 `error` 事件） | index.ts:335-369 | `LoggerService.__init__` / `_push` / `_log_reported`；TS 的 `private` 字段保留原名（`buffer_size`） | `cordis.logger` | 已验证 | test_logger.py |
| `exporter()` | index.ts:375-381 | `exporter()` | `cordis.logger` | 已验证 | test_logger.py |
| `[Service.invoke]`（caller 识别、intercept、fiber 名） | index.ts:383-394 | `LoggerService.__call__` | `cordis.logger` | 已验证 | test_logger.py |
| `hyphenate`（`name ??= hyphenate(fiber.name)`） | index.ts:2、388 | `hyphenate`，移植自 cosmokit 1.8.1 的 `paramCase`（`tokenize(source, [45, 95], 45)`） | `cordis.utils` | 已验证 | 与 cosmokit 1.8.1（`02e691c`，即 rc.16 的 `yarn.lock` 锁定的版本）在 Node 中差分比对：其 `tests/string.spec.ts` 的 `paramCase` 用例，以及穷举和随机共 655,516 个输入，零差异 |
| 静态 `error/info/warn/debug`（static block） | index.ts:396-402 | 同名方法（转调 `self()`） | `cordis.logger` | 已验证 | test_logger.py |

### reflect.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `enhanceAccessError` / `createAccessError`（堆栈拼接的占位错误） | reflect.ts:14-27 | — | — | 不需要 | Python 在访问点直接抛出，traceback 天然以调用方开头（test_reflect.py 以此验证） |
| `RESERVED_WORDS` / `INTERNAL_SERVICES` / `isSpecialProperty` | reflect.ts:29-43 | 同名常量与函数（`_is_number_string`） | `cordis.reflect` | 已验证 | test_reflect.py、test_std.py |
| `declare module`（`get` / `set` / `provide` 挂到 `Context`） | reflect.ts:7-9 | `mixin("_services", ["get", "set", "provide"])` 立的访问器 | `cordis.reflect` | 已验证 | test_service.py、test_reflect.py |
| `Property.Service` / `Property.Accessor` | reflect.ts:69-91 | 同名嵌套类 | `cordis.reflect` | 已验证 | test_associate.py、test_std.py |
| `Impl` | reflect.ts:96-106 | `Impl`（`release` 为 `Future`） | `cordis.reflect` | 已验证 | test_service_dispose.py |
| `locate`（沿 def site 的隔离表上溯到 fiber 的隔离表） | reflect.ts:119-140 | `locate`（返回 `(fiber, impl)`，查不到为 `None`；隔离表 `ChainMap` 的第二层即 JS 的原型） | `cordis.reflect` | 已验证 | test_shadow.py、test_service.py、test_config.py |
| `ServiceRegistry.Events`（`service` / `get` / `set`） | reflect.ts:142-165 | 事件名不变；`thisArg` → 首参 | `cordis.reflect` | 已验证 | test_events.py、test_reflect.py、test_isolate.py |
| handler `get` / `set` / `has` | reflect.ts:178-246 | `Context._get` / `_access` / `_set` / `__contains__`（见“语言机制”） | `cordis.context` | 已验证 | test_reflect.py、test_shadow.py |
| `store` / `props` / `_dependents` / `_events` | reflect.ts:253-257 | 同名字段 + `__init__` 的四次 `mixin` | `cordis.reflect` | 已验证 | test_std.py（`ctx._services.get` 等） |
| `get`（caller 识别；provider 未就绪时按 `locate` 判断） | reflect.ts:289-299 | `get`（`caller` 属性即 `symbols.caller`） | `cordis.reflect` | 已验证 | test_service.py（`ctx.get()` 三个用例）、test_shadow.py |
| `_getImpl`（`strict` 时只找就绪的 provider） | reflect.ts:302-308 | `_get_impl` | `cordis.reflect` | 已验证 | test_service.py |
| `set` | reflect.ts:318-329 | `set` | `cordis.reflect` | 已验证 | test_reflect.py、test_std.py |
| `provide`（含 `withdraw` 等待 dependents） | reflect.ts:343-377 | `provide` | `cordis.reflect` | 已验证 | test_service_dispose.py |
| `notify`（过滤、`symbols.filter` 派生 ctx；监听器失败交组件注册表记录） | reflect.ts:383-401 | `notify`（`_child` + `_filter`） | `cordis.reflect` | 已验证 | test_isolate.py、test_reflect.py、test_config.py |
| `_track` / `_untrack` | reflect.ts:404-414 | `_track` / `_untrack` | `cordis.reflect` | 已验证 | test_service.py、test_isolate.py |
| `accessor` / `namespace` | reflect.ts:422-443 | `accessor` / `namespace` | `cordis.reflect` | 已验证 | test_std.py、test_associate.py |
| `mixin`（生成器；对象与字符串两种 source） | reflect.ts:456-482 | `mixin`（`effect()` 是生成器函数） | `cordis.reflect` | 已验证 | test_associate.py、test_std.py |
| `trace` | reflect.ts:484-486 | `_trace` | `cordis.reflect` | 已实现 | 上游测试未直接覆盖 |
| `_bind` | reflect.ts:489-498 | `_bind` → `Bound` | `cordis.reflect` | 已验证 | test_events.py、test_shadow.py |

### component.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `isApplicable` | component.ts:8-10 | `is_applicable` | `cordis.component` | 已验证 | test_component.py |
| `Inject` 类型（数组或映射） | component.ts:12 | `InjectSpec` | `cordis.component` | 已验证 | test_service.py、test_replace.py |
| `Inject` 装饰器（class / method 两路） | component.ts:25-48 | `Inject`（类装饰器把基类的 `inject` 解析合并进自己的 dict；方法装饰器登记 `_inject`） | `cordis.component` | 已验证 | test_decorator.py |
| `Inject.resolve`（`checkProto` 原型链合并） | component.ts:50-73 | `Inject.resolve`（装饰时已合并，故无 `checkProto` 对应物） | `cordis.component` | 已验证 | test_replace.py、test_intercept.py |
| `Component` 类型族（Function / Constructor / Object）与 `Component.Base` | component.ts:85-119 | `ComponentLike`（`type` 别名）+ `ComponentObject`（`Protocol`）；`name` / `Config` / `inject` 为类或模块属性 | `cordis.component` | 已验证 | test_component.py、test_replace.py |
| `Component.Runtime` | component.ts:126-135 | `Runtime` | `cordis.component` | 已验证 | test_component.py |
| `Component.Parameters` / `Config` / `Instance` / `Args` | component.ts:137-159 | 纯类型；`use` / `plugin` 的 `@overload`（`Fiber[I]` / `Fiber[None]`），`inject` → `Fiber[None]` | `cordis.component` | 已验证 | test_fiber.py::TestAwaitFiber |
| `Component.define` | component.ts:162-164 | `Component.define`（恒等） | `cordis.component` | 已实现 | |
| `declare module`（`inject` / `use` / `plugin` 挂到 `Context`） | component.ts:167-169 | `mixin("_components", ["inject", "use", "plugin"])` 立的访问器 | `cordis.reflect` | 已验证 | 全部 374 用例 |
| `ComponentRegistry.Events`（`fiber` / `replace` / `status` / `error`） | component.ts:171-203 | 事件名不变；签名见 `ComponentRegistry` 类 docstring | `cordis.component` | 已验证 | test_component.py、test_replace.py、test_fiber.py |
| `ComponentRegistry` 构造器（`tracker`、自己的 `EventEmitter`、`EventEmitter.mixin(…, ['on'])`） | component.ts:211-229 | `ComponentRegistry.__init__` + `on` | `cordis.component` | 已验证 | test_component.py |
| `_reportError`（不经 `emit` 的错误处理；监听器的失败丢弃） | component.ts:234-243 | `_report_error` | `cordis.component` | 已验证 | test_events.py（error 事件监听器的失败）、test_fiber.py |
| `_allocateId` | component.ts:246-248 | `_allocate_id` | `cordis.component` | 已验证 | test_component.py（fiber identities） |
| `resolve` / `_forward` / `_create` / `get` / `has` / `_unregister` | component.ts:256-305 | 同名方法（`_aliases` 是 `dict`，JS 是 `WeakMap`） | `cordis.component` | 已验证 | test_component.py、test_replace.py |
| `replace`（别名链、fiber 迁移） | component.ts:315-339 | `replace` | `cordis.component` | 已验证 | test_replace.py |
| `keys` / `values` / `entries` / `forEach` | component.ts:346-375 | `keys` / `values` / `entries` / `for_each` | `cordis.component` | 已验证 | test_component.py |
| `inject` | component.ts:382-384 | `inject`（框架自建的 `ObjectComponent`） | `cordis.component` | 已验证 | test_service.py、test_intercept.py |
| `plugin`（deprecated，`getStack`） | component.ts:390-399 | `plugin`（`@deprecated`，无 `getStack`） | `cordis.component` | 已验证 | test_component.py、test_fiber.py |
| `use` | component.ts:406-427 | `use` | `cordis.component` | 已验证 | 全部 374 用例 |

### service.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `Service` 静态符号常量（8 个） | service.ts:9-45 | 方法名（`init` / `check` / `filter` / `extend` / `merge_intercept` / `resolve_intercept`）；`invoke` → `__call__`；`tracker` 属性；`metadata` 即类型参数 `T` | `cordis.service` | 已验证 | test_invoke.py、test_component.py（service init） |
| 构造器（tracker、可调用化、`provide`） | service.ts:57-76 | `Service.__init__(ctx, name)`（`__call__` 即可调用，无需 `createCallable`） | `cordis.service` | 已验证 | test_service.py、test_invoke.py |
| `[symbols.filter]` | service.ts:83-85 | `Service.filter` | `cordis.service` | 已验证 | test_events.py（Session/Filter） |
| `[symbols.extend]` | service.ts:91-99 | `Service.extend`（`Overlay`） | `cordis.service` | 已验证 | test_invoke.py |
| `[symbols.mergeIntercept]` | service.ts:106-108 | `merge_intercept`（类方法 + 模块级默认实现） | `cordis.service` | 已验证 | test_intercept.py |
| `[symbols.resolveIntercept]`（ctx 链 + 注入配置） | service.ts:116-129 | `resolve_intercept`（类方法 + 模块级实现，供 logger 等非 `Service` 对象复用） | `cordis.service` | 已验证 | test_intercept.py、test_logger.py |
| `[Symbol.hasInstance]`（跨代理的原型链遍历） | service.ts:132-142 | — | — | 不需要 | `isinstance` 原生支持（test_service.py::TestServiceHasInstance 验证语义） |

### utils.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `ValidationError`（`kValidationError` 标记、`formatPath` / `normalizePath`） | utils.ts:7-53 | `ValidationError`（`TypeError` 子类，`issues` 属性；`is_` 即 `isinstance`）、`format_path`、`Issue` / `PathSegment` | `cordis.utils` | 已验证 | test_config.py::TestFiberConfigValidation（issues 与路径） |
| `Tracker` | utils.ts:55-59 | `Tracker` | `cordis.utils` | 已验证 | test_shadow.py、test_service.py |
| `symbols` 表 | utils.ts:65-93 | 属性名约定（见“语言机制”） | `cordis.utils` | 已实现 | |
| `isConstructor`（排除箭头/async/generator） | utils.ts:99-109 | `is_constructor`（`inspect.isclass`；Python 仅类可构造） | `cordis.utils` | 已验证 | test_service.py、test_fiber.py |
| `joinPrototype` / `createCallable`（可调用服务） | utils.ts:112-120、260-268 | `Overlay.__call__`（`__class__` 指向目标类型） | `cordis.utils` | 已验证 | test_invoke.py |
| `isObject` / `isNullable`（后者来自 cosmokit） | utils.ts:122-124 | `is_object`（按 `type(value).__mro__` 判断，不对值调 `isinstance`；enum 成员视作原始值）/ `is_nullable` | `cordis.utils` | 已验证 | test_events.py、test_logger.py |
| `getPropertyDescriptor` | utils.ts:127-134 | `get_property_descriptor`（`Descriptor`；穿透视图与 MRO） | `cordis.utils` | 已验证 | test_service.py（属性注入）、test_std.py |
| `getTraceable` | utils.ts:137-145 | `get_traceable` | `cordis.utils` | 已验证 | test_shadow.py |
| `withProps` / `withProp` / `createShadow` / `createShadowMethod` | utils.ts:148-194 | `with_props` / `with_prop` / `Traceable._create_shadow` / `ShadowMethod` | `cordis.utils` | 已验证 | test_service.py、test_invoke.py、test_shadow.py |
| `getUseSite` | utils.ts:173-175 | `get_use_site` | `cordis.utils` | 已验证 | test_shadow.py |
| `createTraceable` / `applyTraceable`（def site / use site / shadow） | utils.ts:197-258 | `create_traceable` / `apply_traceable` / `Traceable._get` / `_set` | `cordis.utils` | 已验证 | test_shadow.py、test_associate.py |
| `handleError` / `composeError` / `formatError` / `buildStack` | utils.ts:270-325、367-370 | — | — | 不需要 | 见“语言机制”；`formatError` 另见偏离记录 4 |

### 测试即规格

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | ------ | ---- | ---- | ---- |
| `tests/utils.ts`（`schema`、`withTimers`、`captureErrors`、`sleep`、`Session`、`Filter`、`EventService`、`Counter`） | tests/utils.ts:6-107 | `tests/utils.py`（`schema`、`Unhandled`、`Deferred`、`eager`、`then`、`caught`、`race`、`promise_all`、`sleep` / `flush` / `set_immediate` / `advance`、`capture_errors`、`Fn` / `mock`、`Symbol`、`Session`、`Filter`、`Counter`、`EventService`） | `tests/utils.py` | 已验证 | 全部 374 用例 |
| `withTimers(fn)` / `vi.useFakeTimers` | tests/utils.ts:10-20 | `@pytest.mark.looptime`（looptime 假定时器） | `tests/test_effect.py` | 已验证 | effect 的 21 个定时器用例（上游 effect.spec 是唯一用 `withTimers` 的） |
| `vi.advanceTimersByTimeAsync(ms)` | effect.spec.ts | `advance(ms)`（`asyncio.sleep` + 排空就绪队列） | `tests/utils.py` | 已验证 | test_effect.py |
| `sleep(ms)` / `setTimeout(0)` / `setImmediate` | tests/utils.ts:31-33、各 spec | `sleep(ms)`（排空就绪队列，即一个宏任务边界能做完的事）；上游等一个宏任务的地方写 `await sleep()`，`asyncio.sleep(0)` 不够 | `tests/utils.py` | 已验证 | test_effect.py、test_fiber.py |
| `captureErrors(ctx)` | tests/utils.ts:23-29 | `capture_errors(ctx)`（`Reported(fiber, error)` 列表） | `tests/utils.py` | 已验证 | test_fiber.py、test_config.py、test_logger.py 等 |
| `Promise.withResolvers()` | 各 spec | `Deferred()` | `tests/utils.py` | 已验证 | test_config.py、test_fiber.py、test_service_dispose.py |
| `Promise.resolve(p).then(() => cb)` / `.then(() => {}, reason => reason)` | 各 spec | `then(p, cb)` / `caught(p)`（协程立即起步） | `tests/utils.py` | 已验证 | test_effect.py、test_config.py |
| `Promise.all([…fiber…])` | 各 spec | `promise_all(…)`：调用当下即开始等待（`fiber.then()`）。`asyncio.gather()` 对 awaitable 对象要到下一轮循环才启动，期间才开工的 fiber 会被多等 | `tests/utils.py` | 已验证 | test_service_dispose.py（transitive dependencies）、test_replace.py |
| `Promise.race([...])` | replace.spec.ts:192 | `race(…)`（见偏离记录 6） | `tests/utils.py` | 已验证 | test_replace.py |
| `process.on('unhandledRejection', …)` | 各 spec | `Unhandled`（`loop.set_exception_handler`，`collect()` 先 `gc.collect()`） | `tests/utils.py` | 已验证 | test_events.py、test_logger.py |
| `mock.fn`（node:test） | 各 spec | `tests.utils.Fn`（记录调用与返回值，可换实现；按实现的形参个数截断实参） | `tests/utils.py` | 已验证 | 全部 374 用例 |
| `interface EventService extends Pick<EventEmitter<Events>, …>`（给测试服务声明 mixin 方法） | tests/utils.ts:66 | `if TYPE_CHECKING:` 下的同名声明；方法本体由 `EventEmitter.mixin` 在导入时挂上 | `tests/test_events.py` | 已验证 | test_events.py |
| `it.each` | 各 spec | `@pytest.mark.parametrize` | 各 `test_*.py` | 已验证 | test_events.py、test_config.py 等 |
| 18 个 spec 文件、378 个用例（core 17 个文件 349 个，logger 1 个文件 29 个） | tests/*.spec.ts | 18 个 `test_*.py`、374 个用例，断言一一对应（注明处除外；少 4 个见偏离记录 4） | `tests/` | 已验证 | `pytest`：374 passed |

## 偏离记录

| 行为 | JS 版 | Python 版 | 理由 |
| ---- | ----- | --------- | ---- |
| 1. 访问与拒绝类错误的异常类型 | `TypeError`（代理 trap 抛出）或 `Error` | 属性访问错误为 `AttributeError`（without inject / without provide / in inactive context）；拒绝与重名注册为 `RuntimeError`；错误**消息逐字保留** | Python 的属性协议以 `AttributeError` 表达属性失败，跟随宿主语言惯例（原则 2）；测试按消息匹配 |
| 2. `ctx.extend(meta)` 对属性描述符的处理 | `Object.defineProperty` 原样拷贝描述符，`meta` 中的 getter 在派生上下文上继续求值 | 只拷贝**值**（映射条目或 `vars(meta)`） | 分层以值为单位（`ChainMap`）；上游用例只传普通值和普通对象，getter 场景无行为规格 |
| 3. 空聚合错误的构造 | `new AggregateError([], 'empty aggregate')` 任意可构造 | `ExceptionGroup` 拒绝空组；测试以 `exceptions` 属性恒为 `()` 的子类代之 | 语言限制；框架侧行为一致（`expand_error` 逐个展开 `exceptions`，为空则一条也不记录，test_logger.py 验证） |
| 4. 抛出值的形态 | 任何值都能 `throw`：fiber.spec 的两组 `thrown` 各 7 个取值（`undefined`、`null`、`0`、`''`、`'plain'`、`{ code: 1 }`、`Symbol`）；`Promise.reject(undefined)` 也成立 | 只能 `raise` 异常实例，两组各译为 5 个形态各异的异常：`BaseException("base")`、`Exception()`、`ValueError("plain")`、`OSError(1, "with code")`、`str()` 抛错的 `Unprintable()`；config.spec 的 `gate.reject(undefined)` 以 `RuntimeError` 代之 | 语言限制。用例验证的是“不论抛出什么，fiber 都以该值失败并只记录一次”，Python 里对应的取值空间是各种形态的异常；两组各少 2 个，故 Python 共 374 个用例。连带上游把非 Error 值包成 Error 的 `formatError` 无需移植 |
| 5. 取消类异常 | `catch` 捕获一切，没有取消类异常的概念 | 凡对应 JS `catch` 的位置用 `except BaseException`，遇 `SIGNALS`（`asyncio.CancelledError`、`GeneratorExit`、`KeyboardInterrupt`、`SystemExit`）原样抛出，不当作组件失败 | 这几种 `BaseException` 表达的是“停止执行”而非“组件失败”；一律捕获会吞掉任务取消与生成器关闭，使 fiber 卡在加载中。JS 无对应物 |
| 6. replace.spec 的 `Promise.race([provider.restart(), sleep(1000).then(…)])` | `restart()` 同步返回 `undefined`，`Promise.resolve(undefined)` 立即完成，race 实际只验证 provider 在 1 秒内 settle | `provider.restart()` 之后 `await race(provider, not_settled())` | Python 的 `restart()` 同步返回 `None`，不可 await；断言不变 |
| 7. 测试替身 | cause 的 getter 抛错；被撤销的 Proxy；`toJSON()` 抛错；`1n`（bigint）；`process.on('unhandledRejection')`；可 thenable 的实例 | `__cause__` property 抛错的异常类；`__class__` property 抛错的类；`__dict__` property 抛错的类；`int`（期望文本随之由 `"1n"` 变为 `1`）；`Unhandled`（`loop.set_exception_handler` + `gc.collect()`）；实现 `__await__` 的 `Thenable` | Python 无 Proxy、bigint 与进程级 unhandledRejection 事件；被检查的属性一致（test_logger.py、test_events.py、test_fiber.py） |
| 8. reflect.spec "service injection" 的等待 | 两层组件都不 await，内层断言失败不会使用例失败 | 额外 await 外层与内层 fiber | 让断言真正决定用例结果；不改变被检查的行为 |
| 9. 错误的字符串形式 | `String(error)` 带类名前缀，如 `Error: cannot export bad` | 测试里比较的 `str(error)` 只有消息，如 `cannot export bad`；logger 自己格式化错误时经 `to_string()`，同样带类名 | Python 异常的 `str()` 不带类名；日志测试里比较错误文本的期望值据此书写（记录的仍是同一个错误对象） |
| 10. `undefined` 与 `null` | 两个空值，文本分别是 `undefined` 和 `null`；`Number(undefined)` 为 `NaN`，`Number(null)` 为 `0` | 只有 `None`，两处都按 `null` 处理：JS 返回 `undefined` 的地方返回 `None`，日志把 `undefined` 也写成 `null`，`%d` / `%f` 把它格式化为 `0` | 语言限制。无上游用例触及两者的文本差别 |
