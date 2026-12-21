# Cordis core → Python 移植纲要

> 依据 [cordiverse/cordis](https://github.com/cordiverse/cordis) `main` 分支的 `packages/core`，取 `main` 的最新提交 `60f62e3`（2026-12-05）。
> 本文规定移植的原则和验收标准。行为细节以源码和 `packages/core/tests` 为准，不在这里展开。

## 目标

用 Python 重新实现 `packages/core`。core 是插件框架的内核，提供插件的生命周期管理、依赖注入和事件总线。

## 范围

- **做**：core 的九个源文件，约 2420 行。
- **不做**：其余包，它们都是架在 core 之上的插件；逐行翻译；与 JS 版互相调用。

## 原则

1. **结构对应。** 模块、类、方法与源码一一对应，名称保留。这样源码、测试和上游的后续改动都能逐项对照。不为了“更 Pythonic”重组结构。

2. **行为一致，写法从俗。** 可观测的行为以 JS 版为准。实现这些行为所用的语言技巧换成 Python 的惯用写法，Proxy、原型链、Symbol 这类 JS 特有的机制不照搬。两种语言语义不同的地方（例如协程开始执行的时机），迁就 JS 版的行为。

3. **测试即规格。** `packages/core/tests` 是行为的最终依据，翻译成 pytest 后全部通过才算完成。测试没有覆盖到的行为以源码为准，不自行发挥。发现 JS 版的缺陷时，先照原样移植，再登记为偏离。

## 约定

| 事项        | 约定                                                 |
| ----------- | ---------------------------------------------------- |
| 异步模型    | asyncio                                              |
| Python 版本 | 3.12 及以上                                          |
| 命名        | 保留原名，改为蛇形；本来就是小写单词的不变           |
| 包名        | PyPI 包名 `cordis-meta`，导入写 `import cordis`    |
| 取服务      | `ctx.database` 和 `ctx.get('database')` 两种写法并存 |

## 技术栈

项目本身除 `typing_extensions` 外 0 依赖，其余只用标准库。上游类型里有类型参数默认值（如 `Service<out T = never>`）、类型守卫（如 `value is Context`）和 `deprecated` 标记；对应的 TypeVar 默认值、`TypeIs`、`deprecated` 到 Python 3.13 才进标准库，`typing_extensions` 让它们在 3.12 上同样可用。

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

- `packages/core/tests` 的 18 个文件、269 个用例翻译成 pytest 后全部通过；Python 侧共 265 个（fiber.spec 的两组 `thrown` 各由 7 个取值译为 5 个，见偏离记录 4）。
- 与 JS 版行为的任何有意差异，都登记在下面的偏离记录里并写明理由。没有登记的差异按缺陷处理。

## JS → Python 对照表

### 语言机制

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| Proxy：`ReflectService.handler`（属性访问守卫） | — | `Context` 的 `__getattribute__` / `__setattr__` / `__contains__`（`_get` / `_access` / `_set`） | `cordis.context` | 已验证 | test_reflect.py、test_std.py |
| Proxy：`createTraceable`（服务视图） | — | `Traceable`（属性转发视图，`_get` / `_set`） | `cordis.utils` | 已验证 | test_shadow.py、test_service.py |
| Proxy：`withProps` / `withProp` / `createShadow` | — | `Overlay` / `with_prop` / `Traceable._create_shadow` | `cordis.utils` | 已验证 | test_service.py、test_invoke.py |
| Proxy：`createShadowMethod`（方法调用的 `this`） | — | `ShadowMethod` | `cordis.utils` | 已验证 | test_service.py、test_shadow.py |
| Proxy：`NamespaceHandler`（命名空间） | — | `Namespace` | `cordis.reflect` | 已验证 | test_std.py |
| Proxy：`ReflectService.bind`（调用时追踪） | — | `Bound` | `cordis.reflect` | 已验证 | test_events.py、test_shadow.py |
| 原型链（`Object.create` + `getPrototypeOf` 遍历） | — | `ChainMap` 分层（`Context.extend`）与 `Overlay` | `cordis.context`、`cordis.utils` | 已验证 | test_isolate.py、test_invoke.py |
| `Symbol.for('cordis.*')` 协议键 | — | 属性名约定：`_isolate` / `_intercept` / `_shadow` / `_root` / `_filter` / `caller` / `original`；`symbols.invoke` → `__call__`；`init` / `check` / `tracker` / `extend` / `filter` 保留原名 | `cordis.utils`（模块 docstring） | 已验证 | 全部 265 用例 |
| 调用 async 函数立即执行到首个挂起点 | — | `asyncio.eager_task_factory`（`eager` / `ensure_task`） | `cordis.utils` | 已验证 | test_fiber.py、test_update.py |
| `await` 恒让出一个微任务（即使已 settle） | — | `settle()`（已完成的 Future 再 `sleep(0)`） | `cordis.utils` | 已验证 | test_fiber.py（inertia lock 系列） |
| `Promise` / `then` / `Promise.resolve` / `Promise.reject` / `Promise.allSettled` | — | `asyncio.Future` / `then` / `resolved` / `rejected`、`reject` / `gather(return_exceptions=True)` | `cordis.utils`、`cordis.events` | 已验证 | test_events.py、test_service_dispose.py、test_update.py |
| `Promise.withResolvers<void>()` | fiber.ts:602-604 等 | `asyncio.Future` 配 `resolve()` / `reject()`（`cordis.utils`）；测试里是 `Deferred` | `cordis.utils`、`tests/utils.py` | 已验证 | test_update.py、test_fiber.py、test_service_dispose.py |
| `PromiseLike`（`await fiber` 解析为组件实例或 `undefined`；`fiber.then()`） | fiber.ts:683-703 | `Fiber.__await__` / `Fiber.then`（`await_` 保留为 `@deprecated` 别名） | `cordis.fiber` | 已验证 | test_fiber.py::TestAwaitFiber、test_update.py |
| `promise.catch(…)`（丢弃的失败不算 unhandled rejection） | fiber.ts:105-111 | `mark_handled` | `cordis.utils` | 已验证 | test_fiber.py（update does not leak a dropped failure） |
| `.then(…, …).catch(…).finally(…)`（更新链的收尾） | fiber.ts:622-635 | `on_settled(task, on_success, on_failure)`，`finally` 写在回调末尾 | `cordis.utils`、`cordis.fiber` | 已验证 | test_update.py |
| `catch (error)`（JS 什么都能抛） | — | `except BaseException`，遇 `SIGNALS`（`CancelledError` / `GeneratorExit` / `KeyboardInterrupt` / `SystemExit`）原样抛出 | `cordis.utils`、全框架 | 偏离 | 偏离记录 5 |
| 事件循环之外得到的 `Promise.resolve(value)` | — | `completed` / `Fulfilled`（不依赖事件循环的 awaitable） | `cordis.utils` | 已实现 | `fiber.settled()` 在事件循环外的回落。JS 没有"事件循环外"的状态，上游没有也不可能有这个场景的用例；上游的同步回调用例移植后同样没有事件循环，其中调用 disposer 的 9 个（test_events.py、test_logger.py）会走到这条分支，去掉回落即失败；`Fulfilled.__await__` 仍无用例 |
| `AggregateError` | events.ts:6-10 | `BaseExceptionGroup`（成员全是 `Exception` 时即 `ExceptionGroup`） | `cordis.events` | 已验证 | test_events.py、test_logger.py |
| `Error.cause` / `AggregateError.errors`（`expandError`） | logger.ts:88-117 | `__cause__` / `exceptions`（`expand_error`） | `cordis.logger` | 已验证 | test_logger.py |
| `instanceof Error` | logger.ts:93 | `isinstance(value, BaseException)` | `cordis.logger` | 已验证 | test_logger.py、test_fiber.py（thrown） |
| `WeakMap<Exporter, …>` | logger.ts:281 | `weakref.WeakKeyDictionary` | `cordis.logger` | 已验证 | test_logger.py |
| `process.on('unhandledRejection', …)` | — | `loop.set_exception_handler`，检查前 `gc.collect()`（拒绝的 Future 要到回收时才上报） | `tests/utils.py`（`Unhandled`） | 已验证 | test_events.py、test_logger.py |
| `Object.create(null)`（无原型字典，防 `__proto__` 等撞名） | — | `dict`（Python 无对象原型，同名事件天然安全） | `cordis.events` 等 | 已验证 | test_events.py（prototype property names） |
| `typeof`（错误文案） | — | `js_typeof` | `cordis.registry` | 已验证 | test_component.py |
| `JSON.stringify`（日志 `o`/`O` 格式、effect 标签） | logger.ts:39-50 | `_stringify`（环引用输出 `[Circular]`，访问抛错的属性不致失败）/ `_label` | `cordis.logger`、`cordis.reflect` | 已验证 | test_logger.py |
| `WeakRef` | — | `weakref.ref` | `cordis.logger` | 已实现 | |
| `Symbol`（非字符串事件名） | — | 任意可哈希键；测试以 `enum` 成员代之（并按原始值处理，不当 `thisArg`） | `cordis.utils`（`is_object`）、`tests/utils.py` | 已验证 | test_events.py（symbol event names） |
| 装饰器（TC39 class & method decorators + `addInitializer`） | — | `Inject` 作为类装饰器；方法装饰器登记 `_inject`，由 `init_hooks()` 在实例构造时展开 | `cordis.registry` | 已验证 | test_decorator.py |
| `Service<out T = never>`（类型参数默认值） | — | `Service[T]`，`typing_extensions.TypeVar(default=Never, covariant=True)` | `cordis.service` | 已实现 | |
| `Fiber<T = unknown>`（类组件的 fiber 解析为实例） | fiber.ts:139 | `Fiber[T]`（`T` 协变）；`use()` / `plugin()` / `inject()` 以 `@overload` 区分类组件与其它组件 | `cordis.fiber`、`cordis.registry` | 已验证 | test_fiber.py::TestAwaitFiber |
| `declare module` 接口合并（`Context` 上的方法签名） | — | 方法直接定义在 `Context` / 服务类上；`thisArg` 语义改为监听器首参（模块 docstring 载明各内部事件签名） | `cordis.context`、`cordis.events` | 已验证 | test_events.py、test_update.py |
| 静态成员（`static inject` / `Config` / `name` / `provide`） | — | 类属性 | 各组件类 | 已验证 | test_service.py、test_intercept.py |

### context.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `Namespace<C, N>` | context.ts:13-15 | 纯类型；运行期由 `reflect.namespace` 的访问器提供 | — | 不需要 | TS 类型体操，无运行期行为 |
| `interface Context`（服务字段） | context.ts:17-26 | `Context.__init__` 装配 `fiber` / `reflect` / `registry` / `events` / `logger` / `std` | `cordis.context` | 已验证 | test_component.py、test_std.py |
| `Context.root/effect/filter/isolate/intercept` 静态量 | context.ts:29-33 | `_root` / `_filter` / `_isolate` / `_intercept`（下划线即"内部"） | `cordis.context` | 已验证 | test_isolate.py、test_events.py |
| `Context.is` + static block（`Symbol.toPrimitive`、原型标记） | context.ts:35-42 | `Context.is_`（`isinstance`） | `cordis.context` | 已验证 | test_reflect.py |
| `Context` 构造器（自代理、五个服务、`std` 命名空间、清空根 disposables） | context.ts:44-57 | `Context.__init__` | `cordis.context` | 已验证 | test_component.py、test_std.py |
| `[Symbol.for('nodejs.util.inspect.custom')]` | context.ts:59-61 | `__repr__`（`Context <name>`） | `cordis.context` | 已验证 | test_component.py |
| `extend(meta)` | context.ts:63-71 | `Context.extend` | `cordis.context` | 偏离 | 偏离记录 2 |
| `isolate(name, label)` | context.ts:73-77 | `Context.isolate`（默认标签 `object()`） | `cordis.context` | 已验证 | test_isolate.py |
| `intercept(name, config)` | context.ts:79-85 | `Context.intercept` | `cordis.context` | 已验证 | test_intercept.py |

### events.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | --- | --- | --- | --- |
| `aggregate`（把各监听器的失败一并抛出） | events.ts:6-10 | `_aggregate`（`BaseExceptionGroup`） | `cordis.events` | 已验证 | test_events.py（emit / parallel） |
| `EventOptions` | events.ts:35-38 | `EventOptions`（`global` → `global_`） | `cordis.events` | 已验证 | test_events.py |
| `Hook` | events.ts:40-44 | `Hook`（`arity` 记录监听器可接受的参数个数） | `cordis.events` | 已验证 | test_events.py |
| 构造器注册的三个内部钩子（`internal/listener`、`internal/update`、`internal/config`） | events.ts:49-84 | 同名注册于 `EventsService.__init__` | `cordis.events` | 已验证 | test_events.py::TestInternalUpdate、test_update.py |
| `_resolve`（`thisArg` 识别、`internal/dispatch`、过滤器） | events.ts:86-96 | `_resolve` | `cordis.events` | 已验证 | test_events.py |
| `dispatch`（deprecated） | events.ts:99-108 | `dispatch`（`@deprecated`） | `cordis.events` | 已验证 | test_events.py（deprecated dispatch） |
| `parallel` | events.ts:110-117 | `parallel`（`BaseExceptionGroup` 汇总失败） | `cordis.events` | 已验证 | test_events.py |
| `emit`（逐监听器隔离同步失败；异步失败交由注册它的 ctx 记录） | events.ts:119-134 | `emit` | `cordis.events` | 已验证 | test_events.py、test_update.py |
| `serial`（非 nullish 返回值即短路） | events.ts:136-143 | `serial` | `cordis.events` | 已验证 | test_events.py |
| `bail`（非 nullish 返回值即短路） | events.ts:145-152 | `bail` | `cordis.events` | 已验证 | test_events.py |
| `waterfall`（`next()` 一次性防护） | events.ts:154-171 | `waterfall` | `cordis.events` | 已验证 | test_events.py |
| `register` / `unregister` | events.ts:173-193 | `register` / `unregister`（空桶即删） | `cordis.events` | 已验证 | test_events.py |
| `on`（`internal/listener` 可否决；监听器 bind） | events.ts:195-208 | `on` | `cordis.events` | 已验证 | test_events.py、test_update.py |
| `once` | events.ts:210-216 | `once` | `cordis.events` | 已验证 | test_events.py |
| `interface Events`（内部事件签名） | events.ts:219-231 | 事件名不变；`thisArg` → 首参；签名见 `cordis.events` 模块 docstring | `cordis.events` | 已验证 | 全部 265 用例 |

### fiber.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | --- | --- | --- | --- |
| `ValidationError`（`kValidationError` 标记、路径格式化） | fiber.ts:16-44 | `ValidationError`（`is_` 即 `isinstance`） | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberConfigValidation |
| `resolveConfig` | fiber.ts:46-58 | `resolve_config`（`member()` 兼容属性/键两种拼写） | `cordis.fiber` | 已验证 | test_fiber.py、test_replace.py |
| `AsyncDisposable` / `Disposable` / `Effect` 类型 | fiber.ts:60-76 | `AsyncDisposable`（await 得到"待执行的 dispose 函数"）+ 同名类型别名（PEP 695） | `cordis.fiber` | 已验证 | test_dispose.py |
| `EffectMeta` / `EffectRunner` | fiber.ts:78-88 | 同名 dataclass | `cordis.fiber` | 已验证 | test_dispose.py |
| `FiberState`（含 `UPDATING`） | fiber.ts:90-98 | `FiberState`（`enum.Enum`） | `cordis.fiber` | 已验证 | test_fiber.py、test_update.py |
| `Update` / `createUpdate` | fiber.ts:100-111 | `Update` / `_create_update`（`mark_handled`） | `cordis.fiber` | 已验证 | test_update.py |
| `CordisError` / `Code`（新增 `UPDATE_SUPERSEDED`） | fiber.ts:113-126 | `CordisError`（`Code` 内嵌 `enum`） | `cordis.fiber` | 已验证 | test_component.py（inactive context）、test_update.py |
| `Fiber.Options` | fiber.ts:130-137 | `FiberOptions`（回调以 fiber 为首参；`getStack` 见 utils.ts 的"不需要"） | `cordis.fiber` | 已验证 | test_update.py、test_fiber.py |
| `Fiber` 构造器（root / plugin 两分支、`internal/plugin`、`ctx.use()` effect 及其 `dispose_use` 顺序） | fiber.ts:139-257 | `Fiber.__init__`（根 fiber 的 `dispose` 返回可多次 await 的 Future） | `cordis.fiber` | 已验证 | test_component.py、test_fiber.py、test_service_dispose.py |
| `leak` | fiber.ts:259-266 | `leak` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberLeak |
| `name` getter（向根回溯） | fiber.ts:268-275 | `name` property | `cordis.fiber` | 已验证 | test_component.py（context inspect）、test_logger.py |
| `assertActive` | fiber.ts:277-280 | `assert_active` | `cordis.fiber` | 已验证 | test_component.py、test_replace.py |
| `_resolve`（配置管线入口） | fiber.ts:282-285 | `_resolve` | `cordis.fiber` | 已验证 | test_fiber.py、test_replace.py |
| `_resolveUpdate`（从最新往回，首个解析成功者生效，其余以 `UPDATE_SUPERSEDED` 拒绝） | fiber.ts:287-310 | `_resolve_update` | `cordis.fiber` | 已验证 | test_update.py |
| `_applyUpdate` / `_callback`（提交配置；`commit` / `dispose` 回调的失败只记录） | fiber.ts:312-330 | `_apply_update` / `_callback` | `cordis.fiber` | 已验证 | test_update.py、test_fiber.py |
| `_execute`（函数 / 可空 / Promise / 同步迭代器 / 异步迭代器） | fiber.ts:332-382 | `_execute` + `consume_async`（`finally` 关闭过期迭代器） | `cordis.fiber` | 已验证 | test_dispose.py、test_update.py |
| `effect`（收集、meta 层级、epoch、`wrapper.then`） | fiber.ts:384-449 | `effect` + `AsyncDisposable` | `cordis.fiber` | 已验证 | test_dispose.py |
| `getEffects` | fiber.ts:451-455 | `get_effects` | `cordis.fiber` | 已验证 | test_dispose.py |
| `_isAvailable`（`ACTIVE` 与 `UPDATING` 都提供服务） | fiber.ts:457-460 | `Fiber._is_available`（静态方法） | `cordis.fiber` | 已验证 | test_service.py、test_update.py |
| `_getState` / `_updateState`（状态发布后通知服务可用性变化） | fiber.ts:462-487 | `_get_state` / `_update_state` | `cordis.fiber` | 已验证 | test_fiber.py（状态转移）、test_update.py |
| `_checkImpl` | fiber.ts:489-501 | `_check_impl` | `cordis.fiber` | 已验证 | test_isolate.py、test_replace.py |
| `_replace` | fiber.ts:503-518 | `_replace` | `cordis.fiber` | 已验证 | test_replace.py |
| `_refresh` / `_setEpoch`（epoch 字符串） | fiber.ts:520-550 | `_refresh` / `_set_epoch` | `cordis.fiber` | 已验证 | test_update.py、test_fiber.py |
| `_reload`（失败值存入 `_failure`；superseded load 清理） | fiber.ts:552-573 | `_reload` | `cordis.fiber` | 已验证 | test_update.py |
| `_continue`（load 或 update 结束后：目标已变则卸载，否则接手待处理更新） | fiber.ts:575-595 | `_continue` | `cordis.fiber` | 已验证 | test_update.py |
| `_updateActive`（先解析更新再进 `UPDATING`；更新链计入 inertia） | fiber.ts:597-636 | `_update_active` | `cordis.fiber` | 已验证 | test_update.py |
| `_unload`（等待 dependents、并发 dispose、释放 provider、INACTIVE 时接手待处理更新） | fiber.ts:638-681 | `_unload` | `cordis.fiber` | 已验证 | test_service_dispose.py、test_update.py |
| `await`（deprecated） | fiber.ts:683-690 | `__await__`（`await fiber`）；`await_` 为 `@deprecated` 别名 | `cordis.fiber` | 已验证 | test_fiber.py、test_update.py |
| `then` | fiber.ts:692-703 | `then` | `cordis.fiber` | 已验证 | test_fiber.py、test_replace.py |
| `_bump` | fiber.ts:705-708 | `_bump` | `cordis.fiber` | 已验证 | test_update.py |
| `restart`（同步） | fiber.ts:710-714 | `restart` | `cordis.fiber` | 已验证 | test_service.py、test_fiber.py |
| `_updateInactive`（失败或未加载的 fiber 由一次生效的更新重新加载） | fiber.ts:716-736 | `_update_inactive` | `cordis.fiber` | 已验证 | test_update.py、test_fiber.py |
| `update`（更新先入队、在配置被应用时才 resolve；失败不泄露为 unhandled rejection） | fiber.ts:738-754 | `update` | `cordis.fiber` | 已验证 | test_update.py |

### index.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `export *`（七个模块） | index.ts:1-7 | `from .… import …` + `__all__`（不再导出 `is_bailed`） | `cordis/__init__.py` | 已验证 | 全部 265 用例经 `import cordis` 导入 |

### logger.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | --- | --- | --- | --- |
| `LoggerType` / `LoggerMethod` / `Formatter` | logger.ts:7-11 | 同名类型别名 | `cordis.logger` | 已实现 | |
| `LoggerLevel` | logger.ts:13-18 | `LoggerLevel`（`IntEnum`） | `cordis.logger` | 已验证 | test_logger.py |
| `Message` / `Exporter` | logger.ts:20-36 | 同名 dataclass | `cordis.logger` | 已验证 | test_logger.py |
| `stringify`（环引用输出 `[Circular]`） | logger.ts:39-50 | `_stringify` | `cordis.logger` | 已验证 | test_logger.py |
| `safeFormat`（格式化抛错时回落为 `[unformattable]` 或原值） | logger.ts:54-64 | `_safe_format` | `cordis.logger` | 已验证 | test_logger.py::TestFormat |
| `defaultFormatters` / `Logger.format` | logger.ts:66-77、135-170 | `default_formatters` / `Logger.format`（`%s %d %i %f %o %O %c %C`） | `cordis.logger` | 已实现 | 上游测试未断言格式化文本，以源码为准 |
| `LoggerOptions` | logger.ts:79-83 | `LoggerOptions` | `cordis.logger` | 已实现 | |
| `expandError`（`cause` 链、聚合成员、同一错误只记一次） | logger.ts:88-117 | `expand_error` | `cordis.logger` | 已验证 | test_logger.py |
| `Logger.color` / `code` | logger.ts:120-133 | 同名静态方法（int32 哈希一致） | `cordis.logger` | 已实现 | 颜色输出未被上游测试断言 |
| `Logger` 构造器与 `_method`（单个参数交给 `expandError` 决定） | logger.ts:172-191 | `Logger.__init__` / `_method` | `cordis.logger` | 已验证 | test_logger.py |
| `_dispatch`（exporter 失败互不影响；连续失败按 `sn` 只报告一次） | logger.ts:195-241 | `_dispatch` | `cordis.logger` | 已验证 | test_logger.py::TestExporterFailures |
| `_report` | logger.ts:243-248 | `_report` | `cordis.logger` | 已验证 | test_logger.py |
| `c16` / `c256` | logger.ts:251-259 | 同名常量 | `cordis.logger` | 已实现 | |
| `LoggerService.Intercept` | logger.ts:260-265 | `Intercept`（`TypedDict`） | `cordis.logger` | 已验证 | test_logger.py |
| `_states` | logger.ts:281 | `_states`（`WeakKeyDictionary`） | `cordis.logger` | 已验证 | test_logger.py |
| `LoggerService` 构造器（`bufferSize`、`buffer`、exporters） | logger.ts:284-309 | `LoggerService.__init__` / `_push`（`__call__` 提供可调用性） | `cordis.logger` | 已验证 | test_logger.py |
| `exporter()` | logger.ts:311-317 | `exporter()` | `cordis.logger` | 已验证 | test_logger.py |
| `[symbols.invoke]`（caller 识别、intercept、fiber 名） | logger.ts:319-330 | `LoggerService.__call__` | `cordis.logger` | 已验证 | test_logger.py |
| `hyphenate`（`name ??= hyphenate(fiber.name)`） | logger.ts:1、324 | `hyphenate`，移植自 cosmokit 1.8.1 的 `paramCase`（`tokenize(source, [45, 95], 45)`） | `cordis.utils` | 已验证 | 与 cosmokit 1.8.1（`02e691c`，即 cordis `yarn.lock` 锁定的版本）在 Node 中差分比对：其 `tests/string.spec.ts` 的 `paramCase` 用例，以及穷举和随机共 655,516 个输入，零差异 |
| 静态 `error/info/warn/debug`（static block） | logger.ts:332-338 | 同名方法（转调 `self()`） | `cordis.logger` | 已验证 | test_logger.py |

### reflect.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | --- | --- | --- | --- |
| `enhanceAccessError` / `createAccessError`（堆栈拼接的占位错误） | reflect.ts:23-36 | — | — | 不需要 | Python 在访问点直接抛出，traceback 天然以调用方开头（test_reflect.py 以此验证） |
| `RESERVED_WORDS` / `isSpecialProperty` | reflect.ts:38-49 | `RESERVED_WORDS` / `is_special_property`（+ `_is_number_string`） | `cordis.reflect` | 已验证 | test_reflect.py、test_std.py |
| `Property.Service` / `Property.Accessor` | reflect.ts:73-83 | 同名嵌套类 | `cordis.reflect` | 已验证 | test_associate.py、test_std.py |
| `Impl` | reflect.ts:84-95 | `Impl`（`release` 为 `Future`） | `cordis.reflect` | 已验证 | test_service_dispose.py |
| `locate`（沿 def site 的隔离表上溯到 fiber 的隔离表） | reflect.ts:103-122 | `locate`（隔离表 `ChainMap` 的第二层即 JS 的原型） | `cordis.reflect` | 已验证 | test_shadow.py、test_service.py、test_update.py |
| handler `get`（accessor → `internal/get` → `locate`） | reflect.ts:126-155 | `Context._get` / `Context._access` | `cordis.context` | 已验证 | test_reflect.py、test_shadow.py |
| handler `set`（accessor → `internal/set` → `reflect.set`） | reflect.ts:157-181 | `Context._set` | `cordis.context` | 已验证 | test_reflect.py、test_std.py |
| handler `has` | reflect.ts:183-189 | `Context.__contains__` | `cordis.context` | 已验证 | test_std.py |
| `store` / `props` / 混入表 | reflect.ts:192-206 | 同名字段 + `__init__` 的四次 `mixin` | `cordis.reflect` | 已验证 | test_std.py（`ctx.reflect.get` 等） |
| `get` / `_getImpl`（`UPDATING` 期间服务同样可用）/ `set` | reflect.ts:208-231 | `get` / `_get_impl` / `set` | `cordis.reflect` | 已验证 | test_isolate.py、test_reflect.py、test_service.py |
| `provide`（含 `withdraw` 等待 dependents） | reflect.ts:233-269 | `provide` | `cordis.reflect` | 已验证 | test_service_dispose.py |
| `notify`（过滤、`symbols.filter` 派生 ctx；监听器失败交由 logger） | reflect.ts:271-294 | `notify`（`_child` + `_filter`） | `cordis.reflect` | 已验证 | test_isolate.py、test_reflect.py、test_update.py |
| `accessor` / `namespace` | reflect.ts:296-313 | `accessor` / `namespace` | `cordis.reflect` | 已验证 | test_std.py |
| `mixin`（对象与字符串两种 source） | reflect.ts:315-341 | `mixin` | `cordis.reflect` | 已验证 | test_associate.py、test_std.py |
| `trace` | reflect.ts:343-345 | `trace` | `cordis.reflect` | 已实现 | 上游测试未直接覆盖 |
| `bind` | reflect.ts:347-356 | `bind` → `Bound` | `cordis.reflect` | 已验证 | test_events.py、test_shadow.py |

### registry.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | --- | --- | --- | --- |
| `isApplicable` | registry.ts:7-9 | `is_applicable` | `cordis.registry` | 已验证 | test_component.py |
| `Inject` 装饰器（class / method 两路，原型链合并） | registry.ts:17-40 | `Inject`（装饰时把基类的 `inject` 解析合并进自身 dict） | `cordis.registry` | 已验证 | test_decorator.py |
| `Inject.resolve`（`checkProto` 原型链合并） | registry.ts:42-61 | `Inject.resolve`（装饰时已合并，故无 `checkProto` 对应物） | `cordis.registry` | 已验证 | test_replace.py、test_intercept.py |
| `Component` 类型族（Function / Constructor / Object） | registry.ts:63-100 | `Component`（`type` 别名）+ `ComponentObject`（`Protocol`）+ `ObjectComponent`（框架自建对象组件） | `cordis.registry` | 已验证 | test_component.py、test_replace.py |
| `Component.Runtime` | registry.ts:94-99 | `Runtime` | `cordis.registry` | 已验证 | test_component.py |
| `GetComponentInstance`（类组件的 fiber 解析为实例，其余为 `void`） | registry.ts:119-122 | `use` / `plugin` 的 `@overload`（`Fiber[I]` / `Fiber[None]`）；`inject` → `Fiber[None]` | `cordis.registry` | 已验证 | test_fiber.py::TestAwaitFiber |
| `RegistryService` 构造器 | registry.ts:140-145 | `RegistryService.__init__` | `cordis.registry` | 已验证 | 全部 265 用例 |
| `counter` / `size` | registry.ts:147-153 | 同名 property | `cordis.registry` | 已验证 | test_component.py |
| `resolve` / `_forward` / `_create` / `get` / `has` / `_unregister` | registry.ts:155-193 | 同名方法 | `cordis.registry` | 已验证 | test_replace.py |
| `replace`（别名链、fiber 迁移） | registry.ts:195-219 | `replace` | `cordis.registry` | 已验证 | test_replace.py |
| `keys` / `values` / `entries` / `forEach` | registry.ts:221-235 | `keys` / `values` / `entries` / `for_each` | `cordis.registry` | 已验证 | test_component.py |
| `inject` | registry.ts:237-239 | `inject` | `cordis.registry` | 已验证 | test_service.py、test_intercept.py |
| `plugin`（deprecated） | registry.ts:241-245 | `plugin`（`@deprecated`，无 `getStack`） | `cordis.registry` | 已验证 | test_component.py、test_fiber.py |
| `use` | registry.ts:247-258 | `use` | `cordis.registry` | 已验证 | 全部 265 用例 |

### service.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `Service` 静态符号常量 | service.ts:7-14 | 方法名（`init` / `check` / `filter` / `extend` / `merge_intercept` / `resolve_intercept`）；`invoke` → `__call__` | `cordis.service` | 已验证 | test_invoke.py、test_fiber.py |
| 构造器（tracker、`provide`、可调用化） | service.ts:20-37 | `Service.__init__` | `cordis.service` | 已验证 | test_service.py、test_invoke.py |
| `[symbols.filter]` | service.ts:39-41 | `Service.filter` | `cordis.service` | 已验证 | test_events.py（Session/Filter） |
| `[symbols.extend]` | service.ts:43-51 | `Service.extend`（`Overlay`） | `cordis.service` | 已验证 | test_invoke.py |
| `[symbols.mergeIntercept]` | service.ts:53-55 | `merge_intercept`（类方法 + 模块级默认实现） | `cordis.service` | 已验证 | test_intercept.py |
| `[symbols.resolveIntercept]`（ctx 链 + 注入配置） | service.ts:57-70 | `resolve_intercept`（类方法 + 模块级实现，供 logger 等非 Service 对象复用） | `cordis.service` | 已验证 | test_intercept.py、test_logger.py |
| `[Symbol.hasInstance]`（跨代理的原型链遍历） | service.ts:72-82 | — | — | 不需要 | `isinstance` 原生支持（test_service.py::TestServiceHasInstance 验证语义） |

### utils.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | --- | --- | --- | --- |
| `DisposableList`（head/tail 双 `Map` + `WeakMap`） | utils.ts:8-53 | `DisposableList`（`id()` 键代替 WeakMap） | `cordis.utils` | 已验证 | test_utils.py |
| `Tracker` | utils.ts:55-59 | `Tracker` | `cordis.utils` | 已验证 | test_shadow.py、test_service.py |
| `symbols` 表 | utils.ts:61-87 | 属性名约定（见"语言机制"） | `cordis.utils` | 已实现 | |
| `isConstructor`（排除箭头/async/generator） | utils.ts:92-102 | `is_constructor`（`inspect.isclass`；Python 仅类可构造） | `cordis.utils` | 已验证 | test_service.py、test_fiber.py |
| `joinPrototype` / `createCallable`（可调用服务） | utils.ts:104-111、239-246 | `Overlay.__call__`（`__class__` 指向目标类型）；`LoggerService.__call__` | `cordis.utils`、`cordis.logger` | 已验证 | test_invoke.py、test_logger.py |
| `isObject` / `isNullable` | utils.ts:113-115 | `is_object`（按 `type(value).__mro__` 判断，不对值调 `isinstance`；enum 成员视作原始值）/ `is_nullable` | `cordis.utils` | 已验证 | test_events.py、test_logger.py |
| `getPropertyDescriptor` | utils.ts:117-124 | `get_property_descriptor`（穿透视图与 MRO） | `cordis.utils` | 已验证 | test_service.py（属性注入） |
| `getTraceable` | utils.ts:126-134 | `get_traceable` | `cordis.utils` | 已验证 | test_shadow.py |
| `withProps` / `withProp` / `createShadow` / `createShadowMethod` | utils.ts:136-172 | `with_props` / `with_prop` / `Traceable._create_shadow` / `ShadowMethod` | `cordis.utils` | 已验证 | test_service.py、test_invoke.py、test_shadow.py |
| `createTraceable` / `applyTraceable`（def site / use site / shadow） | utils.ts:177-237 | `create_traceable` / `apply_traceable` / `Traceable._get` / `_set` | `cordis.utils` | 已验证 | test_shadow.py、test_associate.py |
| `handleError` / `composeError` / `buildStack`（长堆栈拼接） | utils.ts:248-286、298-301 | — | — | 不需要 | Python 异常自带完整 traceback；JS 机制为弥补 async 栈断裂，测试改为校验 traceback 帧（test_reflect.py::test_access_error） |
| `formatError`（把非 Error 的抛出值包成 Error） | utils.ts:288-296 | — | — | 不需要 | Python 只能抛异常实例，见偏离记录 4 |

### 测试即规格

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | --- | --- | --- | --- | --- |
| `tests/utils.ts`（withTimers、captureLogs、sleep、Session、Filter、Counter、getHookSnapshot） | tests/utils.ts:1-104 | `tests/utils.py`（looptime 标记、`capture_logs`、`Unhandled`、`Deferred`、`promise_all`、`race`、`sleep`/`flush`/`advance`、`Symbol`、`Session.filter`、`Filter`、`Counter`、`get_hook_snapshot`、`Fn` 记录函数） | `tests/utils.py` | 已验证 | 全部 265 用例 |
| `withTimers` / `vi.useFakeTimers` | tests/utils.ts:5-15 | `@pytest.mark.looptime`（looptime 假定时器） | `tests/test_dispose.py`、`tests/test_fiber.py` | 已验证 | dispose/fiber 的定时器用例 |
| `vi.advanceTimersByTimeAsync` / `vi.runAllTimersAsync` | 各 spec | `advance()`（`asyncio.sleep(ms/1000)` + 排空就绪队列）/ `run_all_timers()` | `tests/utils.py` | 已验证 | 同上 |
| `captureLogs(ctx)` | tests/utils.ts:18-25 | `capture_logs(ctx)`（`Logs` 按类型收集 `Message`） | `tests/utils.py` | 已验证 | test_events.py、test_fiber.py、test_logger.py 等 |
| `Promise.withResolvers()` | 各 spec | `Deferred()` | `tests/utils.py` | 已验证 | test_update.py、test_fiber.py、test_service_dispose.py |
| `Promise.all([…fiber…])` | 各 spec | `promise_all(…)`：调用当下即开始等待（`fiber.then()`）。`asyncio.gather()` 对 awaitable 对象要到下一轮循环才启动，期间才开工的 fiber 会被多等 | `tests/utils.py` | 已验证 | test_service_dispose.py（transitive dependencies）、test_replace.py |
| `process.on('unhandledRejection', …)` | 各 spec | `Unhandled`（`loop.set_exception_handler`，`collect()` 先 `gc.collect()`） | `tests/utils.py` | 已验证 | test_events.py、test_logger.py |
| `it.each` | 各 spec | `@pytest.mark.parametrize` | 各 `test_*.py` | 已验证 | test_events.py、test_update.py 等 |
| `mock.fn`（node:test） | 各 spec | `tests.utils.Fn`（记录调用、可换实现） | `tests/utils.py` | 已验证 | 全部 265 用例 |
| 18 个 spec 文件、269 个用例 | tests/*.spec.ts | 18 个 `test_*.py`、265 个用例，断言一一对应（注明处除外；少 4 个见偏离记录 4） | `tests/` | 已验证 | `pytest`：265 passed |



> 依据 [cordiverse/cordis](https://github.com/cordiverse/cordis) `main` 分支的 `packages/core`，取 `main` 的最新提交 `60f62e3`（2026-12-05）。
> 本文规定移植的原则和验收标准。行为细节以源码和 `packages/core/tests` 为准，不在这里展开。

## 偏离记录

| 行为 | JS 版 | Python 版 | 理由 |
| ---- | ----- | --------- | ---- |
| 1. 访问与拒绝类错误的异常类型 | `TypeError`（代理 trap 抛出）或 `Error` | 属性访问错误为 `AttributeError`（without inject / without provide / in inactive context）；拒绝与重名注册为 `RuntimeError`；错误**消息逐字保留** | Python 的属性协议以 `AttributeError` 表达属性失败，跟随宿主语言惯例（原则 2）；测试按消息匹配 |
| 2. `ctx.extend(meta)` 对属性描述符的处理 | `Object.defineProperty` 原样拷贝描述符，`meta` 中的 getter 在派生上下文上继续求值 | 只拷贝**值**（`vars(meta)` / 映射条目） | 分层以值为单位（`ChainMap`）；上游 269 个用例均传普通值，getter 场景无行为规格 |
| 3. 空聚合错误的构造 | `new Error('empty aggregate'); error.errors = []` 任意可构造 | `ExceptionGroup` 拒绝空组；测试以带 `exceptions = []` 属性的子类代之 | 语言限制；框架侧行为一致（读 `exceptions` 属性，为空则按普通错误记录，test_logger.py 验证） |
| 4. fiber.spec 中 `thrown` 的取值 | `[undefined, null, 0, '', 'plain', { code: 1 }, Symbol('thrown')]`：任何值都能 `throw`，fiber 对每一种都以该值失败 | 只能 `raise` 异常实例，译为 5 个形态各异的异常：`BaseException("base")`、`Exception()`、`ValueError("plain")`、`OSError(1, "with code")`、`str()` 抛错的 `Unprintable()` | 语言限制。用例验证的是"不论抛出什么，fiber 都以该值失败并只记录一次"，Python 里对应的取值空间是各种形态的异常；两组各少 2 个，故 Python 共 265 个用例。连带上游把非 Error 值包成 Error 的 `formatError` 无需移植 |
| 5. 取消类异常 | `catch` 捕获一切，没有取消类异常的概念 | 凡对应 JS `catch` 的位置用 `except BaseException`，遇 `SIGNALS`（`asyncio.CancelledError`、`GeneratorExit`、`KeyboardInterrupt`、`SystemExit`）原样抛出，不当作组件失败 | 这几种 `BaseException` 表达的是"停止执行"而非"组件失败"；一律捕获会吞掉任务取消与生成器关闭，使 fiber 卡在加载中。JS 无对应物 |
| 6. replace.spec 的 `Promise.race([provider.restart(), sleep(1000).then(…)])` | `restart()` 同步返回 `undefined`，`Promise.resolve(undefined)` 立即完成，race 实际只验证 provider 在 1 秒内 settle | `provider.restart()` 之后 `await race(provider, not_settled())` | Python 的 `restart()` 同步返回 `None`，不可 await；断言不变 |
| 7. 测试替身 | cause 的 getter 抛错；被撤销的 Proxy；`toJSON()` 抛错；`1n`（bigint）；`process.on('unhandledRejection')` | `__cause__` property 抛错的异常类；`__class__` property 抛错的类；`__dict__` property 抛错的类；`int`（Python 无 bigint）；`Unhandled`（`loop.set_exception_handler` + `gc.collect()`） | Python 无 Proxy、bigint 与进程级 unhandledRejection 事件；被检查的属性一致（test_logger.py、test_events.py） |
| 8. reflect.spec "service injection" 的等待 | 两层组件都不 await，内层断言失败不会使用例失败 | 额外 await 外层与内层 fiber | 让断言真正决定用例结果；不改变被检查的行为 |
| 9. 错误的字符串形式 | `String(error)` 带类名前缀，如 `Error: cannot export bad` | `str(error)` 只有消息，如 `cannot export bad` | Python 异常的 `str()` 不带类名；日志测试里比较错误文本的期望值据此书写（记录的仍是同一个错误对象） |
