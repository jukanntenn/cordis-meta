# Cordis core → Python 移植纲要

> 依据 [cordiverse/cordis](https://github.com/cordiverse/cordis) `main` 分支的 `packages/core`，取 `main` 的最新提交 `7e04ed8`（2026-11-28）。
> 本文规定移植的原则和验收标准。行为细节以源码和 `packages/core/tests` 为准，不在这里展开。

## 目标

用 Python 重新实现 `packages/core`。core 是插件框架的内核，提供插件的生命周期管理、依赖注入和事件总线。

## 范围

- **做**：core 的九个源文件，约 2110 行。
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
| 包名        | PyPI 包名 `cordis-py`，导入写 `import cordis`        |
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

- `packages/core/tests` 的 18 个文件、215 个用例翻译成 pytest 后全部通过。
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
| `Symbol.for('cordis.*')` 协议键 | — | 属性名约定：`_isolate` / `_intercept` / `_shadow` / `_root` / `_filter` / `caller` / `original`；`symbols.invoke` → `__call__`；`init` / `check` / `tracker` / `extend` / `filter` 保留原名 | `cordis.utils`（模块 docstring） | 已验证 | 全部 215 用例 |
| 调用 async 函数立即执行到首个挂起点 | — | `asyncio.eager_task_factory`（`eager` / `ensure_task`） | `cordis.utils` | 已验证 | test_fiber.py、test_update.py |
| `await` 恒让出一个微任务（即使已 settle） | — | `settle()`（已完成的 Future 再 `sleep(0)`） | `cordis.utils` | 已验证 | test_fiber.py（inertia lock 系列） |
| `Promise` / `then` / `Promise.resolve` / `Promise.allSettled` | — | `asyncio.Future` / `then` / `resolved` / `settle` / `gather(return_exceptions=True)` | `cordis.utils`、`cordis.events` | 已验证 | test_events.py、test_service_dispose.py |
| 事件循环之外得到的 `Promise.resolve(value)` | — | `completed` / `Fulfilled`（不依赖事件循环的 awaitable） | `cordis.utils` | 已实现 | `fiber.settled()` 在事件循环外的回落。JS 没有"事件循环外"的状态，上游没有也不可能有这个场景的用例；上游的同步回调用例移植后同样没有事件循环，其中调用 disposer 的 9 个（test_events.py、test_logger.py）会走到这条分支，去掉回落即失败；`Fulfilled.__await__` 仍无用例 |
| `AggregateError` | — | `ExceptionGroup` | `cordis.events` | 已验证 | test_events.py |
| `Object.create(null)`（无原型字典，防 `__proto__` 等撞名） | — | `dict`（Python 无对象原型，同名事件天然安全） | `cordis.events` 等 | 已验证 | test_events.py（prototype property names） |
| `typeof`（错误文案） | — | `js_typeof` | `cordis.registry` | 已验证 | test_component.py |
| `JSON.stringify`（日志 `o`/`O` 格式、effect 标签） | — | `_stringify` / `_label` | `cordis.logger`、`cordis.reflect` | 已实现 | |
| `WeakRef` | — | `weakref.ref` | `cordis.logger` | 已实现 | |
| `Symbol`（非字符串事件名） | — | 任意可哈希键；测试以 `enum` 成员代之（并按原始值处理，不当 `thisArg`） | `cordis.utils`（`is_object`）、`tests/utils.py` | 已验证 | test_events.py（symbol event names） |
| 装饰器（TC39 class & method decorators + `addInitializer`） | — | `Inject` 作为类装饰器；方法装饰器登记 `_inject`，由 `init_hooks()` 在实例构造时展开 | `cordis.registry` | 已验证 | test_decorator.py |
| `Service<out T = never>`（类型参数默认值） | — | `Service[T]`，`typing_extensions.TypeVar(default=Never, covariant=True)` | `cordis.service` | 已实现 | |
| `declare module` 接口合并（`Context` 上的方法签名） | — | 方法直接定义在 `Context` / 服务类上；`thisArg` 语义改为监听器首参（模块 docstring 载明各内部事件签名） | `cordis.context`、`cordis.events` | 已验证 | test_events.py |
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
| --- | ---- | ------ | ---- | ---- | ---- |
| `isBailed` | events.ts:6-8 | `is_bailed` | `cordis.events` | 已验证 | test_events.py |
| `EventOptions` | events.ts:33-36 | `EventOptions`（`global` → `global_`） | `cordis.events` | 已验证 | test_events.py |
| `Hook` | events.ts:38-42 | `Hook`（`arity` 记录监听器可接受的参数个数） | `cordis.events` | 已验证 | test_events.py |
| 构造器注册的三个内部钩子（`internal/listener`、`internal/update`、`internal/config`） | events.ts:47-82 | 同名注册于 `EventsService.__init__` | `cordis.events` | 已验证 | test_events.py::TestInternalUpdate、test_fiber.py |
| `_resolve`（`thisArg` 识别、`internal/dispatch`、过滤器） | events.ts:84-94 | `_resolve` | `cordis.events` | 已验证 | test_events.py |
| `dispatch`（deprecated） | events.ts:96-106 | `dispatch`（`@deprecated`） | `cordis.events` | 已验证 | test_events.py（deprecated dispatch） |
| `parallel` | events.ts:108-117 | `parallel`（`ExceptionGroup` 汇总失败） | `cordis.events` | 已验证 | test_events.py |
| `emit` | events.ts:119-124 | `emit` | `cordis.events` | 已验证 | test_events.py |
| `serial` | events.ts:126-133 | `serial` | `cordis.events` | 已验证 | test_events.py |
| `bail` | events.ts:135-142 | `bail` | `cordis.events` | 已验证 | test_events.py |
| `waterfall`（`next()` 一次性防护） | events.ts:144-161 | `waterfall` | `cordis.events` | 已验证 | test_events.py |
| `register` / `unregister` | events.ts:163-183 | `register` / `unregister`（空桶即删） | `cordis.events` | 已验证 | test_events.py |
| `on`（`internal/listener` 可否决；监听器 bind） | events.ts:185-198 | `on` | `cordis.events` | 已验证 | test_events.py、test_intercept.py |
| `once` | events.ts:200-206 | `once` | `cordis.events` | 已验证 | test_events.py |
| `interface Events`（内部事件签名） | events.ts:209-221 | 事件名不变；`thisArg` → 首参；签名见 `cordis.events` 模块 docstring | `cordis.events` | 已验证 | 全部 215 用例 |

### fiber.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `ValidationError`（`kValidationError` 标记、路径格式化） | fiber.ts:14-44 | `ValidationError`（`is_` 即 `isinstance`） | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberConfigValidation |
| `resolveConfig` | fiber.ts:46-58 | `resolve_config`（`member()` 兼容属性/键两种拼写） | `cordis.fiber` | 已验证 | test_fiber.py、test_replace.py |
| `Disposable` / `AsyncDisposable` / `Effect` 类型 | fiber.ts:60-77 | 同名类型别名（PEP 695） | `cordis.fiber` | 已实现 | |
| `EffectMeta` / `EffectRunner` | fiber.ts:78-88 | 同名 dataclass | `cordis.fiber` | 已验证 | test_dispose.py |
| `FiberState` | fiber.ts:90-97 | `FiberState`（`enum.Enum`） | `cordis.fiber` | 已验证 | test_fiber.py |
| `CordisError` / `Code` | fiber.ts:99-111 | `CordisError`（`Code` 内嵌 `enum`） | `cordis.fiber` | 已验证 | test_component.py（inactive context） |
| `Fiber.Options` | fiber.ts:115-122 | `FiberOptions`（回调以 fiber 为首参；`getStack` 见"不需要"） | `cordis.fiber` | 已实现 | |
| `Fiber` 构造器（root / plugin 两分支、`internal/plugin`、`ctx.use()` effect） | fiber.ts:124-231 | `Fiber.__init__` | `cordis.fiber` | 已验证 | test_component.py、test_fiber.py |
| `leak` | fiber.ts:233-240 | `leak` | `cordis.fiber` | 已验证 | test_fiber.py::TestFiberLeak |
| `name` getter（向根回溯） | fiber.ts:242-249 | `name` property | `cordis.fiber` | 已验证 | test_component.py（context inspect）、test_logger.py |
| `assertActive` | fiber.ts:251-254 | `assert_active` | `cordis.fiber` | 已验证 | test_component.py、test_replace.py |
| `_resolve`（配置管线入口） | fiber.ts:256-259 | `_resolve` | `cordis.fiber` | 已验证 | test_fiber.py、test_replace.py |
| `_execute`（函数 / 可空 / Promise / 同步迭代器 / 异步迭代器） | fiber.ts:261-311 | `_execute` + `consume_async`（`finally` 关闭过期迭代器） | `cordis.fiber` | 已验证 | test_dispose.py、test_update.py |
| `effect`（收集、meta 层级、epoch、`wrapper.then`） | fiber.ts:313-378 | `effect` + `AsyncDisposable`（await 得到"待执行的 dispose 函数"） | `cordis.fiber` | 已验证 | test_dispose.py |
| `getEffects` | fiber.ts:380-384 | `get_effects` | `cordis.fiber` | 已验证 | test_dispose.py |
| `_getState` / `_updateState` | fiber.ts:386-406 | `_get_state` / `_update_state` | `cordis.fiber` | 已验证 | test_fiber.py（状态转移） |
| `_checkImpl` | fiber.ts:408-420 | `_check_impl` | `cordis.fiber` | 已验证 | test_isolate.py、test_replace.py |
| `_replace` | fiber.ts:422-437 | `_replace` | `cordis.fiber` | 已验证 | test_replace.py |
| `_refresh` / `_setEpoch`（epoch 字符串） | fiber.ts:439-469 | `_refresh` / `_set_epoch` | `cordis.fiber` | 已验证 | test_update.py、test_fiber.py |
| `_reload`（superseded load 清理） | fiber.ts:471-500 | `_reload` | `cordis.fiber` | 已验证 | test_update.py |
| `_unload`（等待 dependents、并发 dispose、释放 provider） | fiber.ts:502-539 | `_unload` | `cordis.fiber` | 已验证 | test_service_dispose.py |
| `await` | fiber.ts:541-547 | `await_`（Python 关键字） | `cordis.fiber` | 已验证 | test_fiber.py、test_update.py |
| `restart` | fiber.ts:549-555 | `restart` | `cordis.fiber` | 已验证 | test_service.py、test_update.py |
| `update`（监听器可否决；失败不泄露为 unhandled rejection） | fiber.ts:557-577 | `update` | `cordis.fiber` | 偏离 | 偏离记录 4 |
| `use()` 返回的 `Object.create(fiber)` 包装 | fiber.ts:249-253 | 直接返回 `Fiber` 本体（`__await__` 提供 awaitable 语义） | `cordis.fiber` | 偏离 | 偏离记录 5 |

### index.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `export *`（七个模块） | index.ts:1-7 | `from .… import …` + `__all__` | `cordis/__init__.py` | 已验证 | 全部 215 用例经 `import cordis` 导入 |

### logger.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `LoggerType` / `LoggerMethod` / `Formatter` | logger.ts:7-11 | 同名类型别名 | `cordis.logger` | 已实现 | |
| `LoggerLevel` | logger.ts:13-18 | `LoggerLevel`（`IntEnum`） | `cordis.logger` | 已验证 | test_logger.py |
| `Message` / `Exporter` | logger.ts:20-36 | 同名 dataclass | `cordis.logger` | 已验证 | test_logger.py |
| `defaultFormatters` / `Logger.format` | logger.ts:38-49、80-112 | `default_formatters` / `Logger.format`（`%s %d %i %f %o %O %c %C`） | `cordis.logger` | 已实现 | 上游测试未断言格式化文本，以源码为准 |
| `isAggregateError` | logger.ts:60-62 | `aggregate_errors`（读 `exceptions` 属性） | `cordis.logger` | 已验证 | test_logger.py |
| `Logger.color` / `code` | logger.ts:65-78 | 同名静态方法（int32 哈希一致） | `cordis.logger` | 已实现 | 颜色输出未被上游测试断言 |
| `Logger` 构造器与 `_method`（`cause` 剥离、聚合平铺） | logger.ts:114-144 | `Logger.__init__` / `_method` | `cordis.logger` | 已验证 | test_logger.py |
| `c16` / `c256` | logger.ts:147-154 | 同名常量 | `cordis.logger` | 已实现 | |
| `LoggerService.Intercept` | logger.ts:156-160 | `Intercept`（`TypedDict`） | `cordis.logger` | 已验证 | test_logger.py |
| `LoggerService` 构造器（可调用化 + 缓冲 exporter） | logger.ts:178-203 | `LoggerService.__init__` / `_push`（`__call__` 提供可调用性） | `cordis.logger` | 已验证 | test_logger.py |
| `exporter()` | logger.ts:205-211 | `exporter()` | `cordis.logger` | 已验证 | test_logger.py |
| `[symbols.invoke]`（caller 识别、intercept、fiber 名） | logger.ts:213-224 | `LoggerService.__call__` | `cordis.logger` | 已验证 | test_logger.py |
| `hyphenate`（`name ??= hyphenate(fiber.name)`） | logger.ts:1、218 | `hyphenate`，移植自 cosmokit 1.8.1 的 `paramCase`（`tokenize(source, [45, 95], 45)`） | `cordis.utils` | 已验证 | 与 cosmokit 1.8.1（`02e691c`，即 cordis `yarn.lock` 锁定的版本）在 Node 中差分比对：其 `tests/string.spec.ts` 的 `paramCase` 用例，以及穷举和随机共 655,516 个输入，零差异 |
| 静态 `error/info/warn/debug` | logger.ts:226-232 | 同名方法（转调 `self()`） | `cordis.logger` | 已验证 | test_logger.py |

### reflect.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `enhanceAccessError` / `createAccessError`（堆栈拼接的占位错误） | reflect.ts:23-36 | — | — | 不需要 | Python 在访问点直接抛出，traceback 天然以调用方开头（test_reflect.py 以此验证） |
| `RESERVED_WORDS` / `isSpecialProperty` | reflect.ts:38-49 | `RESERVED_WORDS` / `is_special_property`（+ `_is_number_string`） | `cordis.reflect` | 已验证 | test_reflect.py、test_std.py |
| `Property.Service` / `Property.Accessor` | reflect.ts:71-83 | 同名嵌套类 | `cordis.reflect` | 已验证 | test_associate.py、test_std.py |
| `Impl` | reflect.ts:85-95 | `Impl`（`release` 为 `Future`） | `cordis.reflect` | 已验证 | test_service_dispose.py |
| `locate` | reflect.ts:103-122 | `locate` | `cordis.reflect` | 已验证 | test_shadow.py、test_service.py |
| handler `get`（accessor → `internal/get` → `locate`） | reflect.ts:126-155 | `Context._get` / `Context._access` | `cordis.context` | 已验证 | test_reflect.py、test_shadow.py |
| handler `set`（accessor → `internal/set` → `reflect.set`） | reflect.ts:157-181 | `Context._set` | `cordis.context` | 已验证 | test_reflect.py、test_std.py |
| handler `has` | reflect.ts:183-189 | `Context.__contains__` | `cordis.context` | 已验证 | test_std.py |
| `store` / `props` / 混入表 | reflect.ts:192-206 | 同名字段 + `__init__` 的四次 `mixin` | `cordis.reflect` | 已验证 | test_std.py（`ctx.reflect.get` 等） |
| `get` / `_getImpl` / `set` | reflect.ts:208-231 | `get` / `_get_impl` / `set` | `cordis.reflect` | 已验证 | test_isolate.py、test_reflect.py |
| `provide`（含 `withdraw` 等待 dependents） | reflect.ts:233-269 | `provide` | `cordis.reflect` | 已验证 | test_service_dispose.py |
| `notify`（过滤、`symbols.filter` 派生 ctx） | reflect.ts:271-290 | `notify`（`_child` + `_filter`） | `cordis.reflect` | 已验证 | test_isolate.py、test_reflect.py |
| `accessor` / `namespace` | reflect.ts:292-309 | `accessor` / `namespace` | `cordis.reflect` | 已验证 | test_std.py |
| `mixin`（对象与字符串两种 source） | reflect.ts:311-337 | `mixin` | `cordis.reflect` | 已验证 | test_associate.py、test_std.py |
| `trace` | reflect.ts:339-341 | `trace` | `cordis.reflect` | 已实现 | 上游测试未直接覆盖 |
| `bind` | reflect.ts:343-352 | `bind` → `Bound` | `cordis.reflect` | 已验证 | test_events.py、test_shadow.py |

### registry.ts

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `isApplicable` | registry.ts:7-9 | `is_applicable` | `cordis.registry` | 已验证 | test_component.py |
| `Inject` 装饰器（class / method 两路，原型链合并） | registry.ts:17-40 | `Inject`（装饰时把基类的 `inject` 解析合并进自身 dict） | `cordis.registry` | 已验证 | test_decorator.py |
| `Inject.resolve`（`checkProto` 原型链合并） | registry.ts:42-61 | `Inject.resolve`（装饰时已合并，故无 `checkProto` 对应物） | `cordis.registry` | 已验证 | test_replace.py、test_intercept.py |
| `Component` 类型族（Function / Constructor / Object） | registry.ts:63-100 | `Component`（`type` 别名）+ `ComponentObject`（`Protocol`）+ `ObjectComponent`（框架自建对象组件） | `cordis.registry` | 已验证 | test_component.py、test_replace.py |
| `Component.Runtime` | registry.ts:94-99 | `Runtime` | `cordis.registry` | 已验证 | test_component.py |
| `RegistryService` 构造器 | registry.ts:132-137 | `RegistryService.__init__` | `cordis.registry` | 已验证 | 全部 215 用例 |
| `counter` / `size` | registry.ts:139-145 | 同名 property | `cordis.registry` | 已验证 | test_component.py |
| `resolve` / `_forward` / `_create` / `get` / `has` / `_unregister` | registry.ts:147-185 | 同名方法 | `cordis.registry` | 已验证 | test_replace.py |
| `replace`（别名链、fiber 迁移） | registry.ts:187-211 | `replace` | `cordis.registry` | 已验证 | test_replace.py |
| `keys` / `values` / `entries` / `forEach` | registry.ts:213-227 | `keys` / `values` / `entries` / `for_each` | `cordis.registry` | 已验证 | test_component.py |
| `inject` | registry.ts:229-231 | `inject` | `cordis.registry` | 已验证 | test_service.py、test_intercept.py |
| `plugin`（deprecated） | registry.ts:233-237 | `plugin`（`@deprecated`，无 `getStack`） | `cordis.registry` | 已验证 | test_component.py |
| `use` | registry.ts:239-254 | `use` | `cordis.registry` | 已验证 | 全部 215 用例 |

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
| --- | ---- | ---- | ---- | ---- | ---- |
| `DisposableList`（head/tail 双 `Map` + `WeakMap`） | utils.ts:8-53 | `DisposableList`（`id()` 键代替 WeakMap） | `cordis.utils` | 已验证 | test_utils.py |
| `Tracker` | utils.ts:55-59 | `Tracker` | `cordis.utils` | 已验证 | test_shadow.py、test_service.py |
| `symbols` 表 | utils.ts:61-87 | 属性名约定（见"语言机制"） | `cordis.utils` | 已实现 | |
| `isConstructor`（排除箭头/async/generator） | utils.ts:92-102 | `is_constructor`（`inspect.isclass`；Python 仅类可构造） | `cordis.utils` | 已验证 | test_service.py、test_fiber.py |
| `joinPrototype` / `createCallable`（可调用服务） | utils.ts:104-111、239-246 | `Overlay.__call__`（`__class__` 指向目标类型）；`LoggerService.__call__` | `cordis.utils`、`cordis.logger` | 已验证 | test_invoke.py、test_logger.py |
| `isObject` / `isNullable` | utils.ts:113-115 | `is_object`（enum 成员视作原始值）/ `is_nullable` | `cordis.utils` | 已验证 | test_events.py |
| `getPropertyDescriptor` | utils.ts:117-124 | `get_property_descriptor`（穿透视图与 MRO） | `cordis.utils` | 已验证 | test_service.py（属性注入） |
| `getTraceable` | utils.ts:126-134 | `get_traceable` | `cordis.utils` | 已验证 | test_shadow.py |
| `createTraceable` / `applyTraceable`（def site / use site / shadow） | utils.ts:150-237 | `create_traceable` / `apply_traceable` / `Traceable._get` / `_set` | `cordis.utils` | 已验证 | test_shadow.py、test_associate.py |
| `handleError` / `composeError` / `buildStack`（长堆栈拼接） | utils.ts:248-298 | — | — | 不需要 | Python 异常自带完整 traceback；JS 机制为弥补 async 栈断裂，测试改为校验 traceback 帧（test_reflect.py::test_access_error） |

### 测试即规格

| JS | 位置 | Python | 位置 | 状态 | 依据 |
| --- | ---- | ------ | ---- | ---- | ---- |
| `tests/utils.ts`（withTimers、sleep、Session、Filter、Counter、getHookSnapshot） | tests/utils.ts:1-94 | `tests/utils.py`（looptime 标记、`sleep`/`flush`/`advance`、`Symbol`、`Session.filter`、`Filter`、`Counter`、`get_hook_snapshot`、`Fn` 记录函数） | `tests/utils.py` | 已验证 | 全部 215 用例 |
| `withTimers` / `vi.useFakeTimers` | tests/utils.ts:5-15 | `@pytest.mark.looptime`（looptime 假定时器） | `tests/test_dispose.py`、`tests/test_fiber.py` | 已验证 | dispose/fiber 的定时器用例 |
| `vi.advanceTimersByTimeAsync` / `vi.runAllTimersAsync` | 各 spec | `advance()`（`asyncio.sleep(ms/1000)` + 排空就绪队列）/ `run_all_timers()` | `tests/utils.py` | 已验证 | 同上 |
| `it.each` | 各 spec | `@pytest.mark.parametrize` | 各 `test_*.py` | 已验证 | test_events.py、test_update.py 等 |
| `mock.fn`（node:test） | 各 spec | `tests.utils.Fn`（记录调用、可换实现） | `tests/utils.py` | 已验证 | 全部 215 用例 |
| 18 个 spec 文件、215 个用例 | tests/*.spec.ts | 18 个 `test_*.py`、215 个用例，断言一一对应（注明处除外） | `tests/` | 已验证 | `pytest`：215 passed |

## 偏离记录

| 行为 | JS 版 | Python 版 | 理由 |
| ---- | ----- | --------- | ---- |
| 1. 访问与拒绝类错误的异常类型 | `TypeError`（代理 trap 抛出）或 `Error` | 属性访问错误为 `AttributeError`（without inject / without provide / in inactive context）；拒绝与重名注册为 `RuntimeError`；错误**消息逐字保留** | Python 的属性协议以 `AttributeError` 表达属性失败，跟随宿主语言惯例（原则 2）；测试按消息匹配 |
| 2. `ctx.extend(meta)` 对属性描述符的处理 | `Object.defineProperty` 原样拷贝描述符，`meta` 中的 getter 在派生上下文上继续求值 | 只拷贝**值**（`vars(meta)` / 映射条目） | 分层以值为单位（`ChainMap`）；上游 215 个用例均传普通值，getter 场景无行为规格 |
| 3. 空聚合错误的构造 | `new Error('empty aggregate'); error.errors = []` 任意可构造 | `ExceptionGroup` 拒绝空组；测试以带 `exceptions = []` 属性的子类代之 | 语言限制；框架侧行为一致（读 `exceptions` 属性，为空则按普通错误记录，test_logger.py 验证） |
| 4. `fiber.update()` 被监听器否决时的返回值 | `undefined` | 已完成的 Future（`resolved(None)`） | `void \| Promise` 并集在 Python 统一为可 await 对象；可观察行为一致（可 await、失败不会成为 unhandled rejection） |
| 5. `ctx.use()` 的返回值 | 以 fiber 为原型的包装对象，附 `then`（await 后得到 fiber） | `Fiber` 本体，`__await__` 直接提供 awaitable 语义 | Python 无需包装即可兼作 fiber 与 awaitable；`uid` / `state` / `inertia` 的读取与 JS 一致（test_fiber.py 已注明） |
