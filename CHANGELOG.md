# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/2.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0rc1] - 2026-12-26

### Added

- `EventEmitter`, `EventEmitter.mixin()` and `EventEmitterOptions`: events that belong to a context, which owns the listeners registered through it. A fiber, the service registry, the component registry and a service of the user's own each hold an emitter and forward part of its methods to it.
- `ComponentRegistry` (`ctx._components`, with the events `fiber`, `replace`, `status` and `error`) and `ServiceRegistry` (`ctx._services`, with the events `service`, `get` and `set`). `ctx.fiber.on('update', …)` applies a configuration update to a running component.
- `ctx._components.on('error', …)` receives the errors that cannot be thrown to a caller, such as a failed disposal or the rejected result of an asynchronous listener.
- `FiberError` with the codes `NOT_LIVE`, `DISPOSED` and `PENDING`, and `UpdateSupersededError`.
- `Fiber.settle()`, `Fiber.snapshot`, `Fiber.inertia`, `Fiber.is_live`, `Fiber.is_ready`, `Fiber.is_disposed` and the state `VALIDATING`.
- `Fiber.set_inject()` changes the dependencies of a fiber, keeping its execution when every service still resolves to the implementation it holds.
- `Fiber.signal` is an `AbortSignal` that aborts as soon as the fiber starts unloading. `AbortController`, `AbortSignal` and `AbortError` follow MDN.
- `Fiber.task()` runs a task whose settling the unloading of the fiber waits for.
- `SuppressedError`: the failures folded into one when several disposers fail.
- `Component.define()` and the type `ComponentLike`.
- `get_use_site()`.

### Changed

- The core is now aligned with cordis `v4.0.0-rc.16`, including its logger package `@cordisjs/logger`.
- `ctx.use()`, `ctx.plugin()` and `ctx.inject()` return an awaitable fiber that resolves to the instance of a class component and to `None` otherwise. A fiber that is not active rejects with a `FiberError`: `PENDING` lists the missing services, `DISPOSED` is for a disposed fiber, and a failed fiber rejects with its own reason. `Fiber.then()` goes with it.
- A fiber takes `update()` calls while it runs: an update resolves once its config is applied, the latest valid update supersedes the earlier ones, and the services of the fiber stay available while it is `UPDATING`. `Fiber.update()` takes a config only.
- The `Config` of a component is a Standard Schema V1 validator, and it may validate asynchronously. A validator of `FiberOptions` can wrap the default step. An invalid config fails the fiber with a `ValidationError` that keeps the issues.
- A fiber accepts effects, listeners and tasks only while it is live (`LOADING`, `ACTIVE` or `UPDATING`) and raises `FiberError` with the code `NOT_LIVE` otherwise. `Fiber.assert_live()` replaces `assert_active()`, and `Fiber.id` replaces `uid`.
- `Fiber.effect()` returns an `AsyncDisposable`: calling it disposes, and awaiting it waits for an asynchronous setup to settle and yields a handle to the same disposal. A setup that fails rolls back what it had collected.
- `Fiber.get_effects()` returns trees of `EffectMetadata` with the label of each effect. `Fiber.leak()` returns nothing.
- `Fiber.restart()` returns immediately; await the fiber to wait for the restart.
- `ctx.emit()` runs every listener and raises the synchronous failures together. The asynchronous failure of a listener is reported for the context that registered it.
- `Service()` takes the name of the service as a required argument.
- The logger is a component: `await ctx.use(LoggerService)` provides `std:logger`, which `ctx.get('std:logger')` reads.
- The logger keeps working on values it cannot inspect and on failing exporters. It logs an error together with its cause, an aggregate by its members and a `SuppressedError` by what it suppressed, and logs the errors that the component registry reports. A run of failures of an exporter is reported once, ordered by message rather than by when the export settles.
- A cancellation such as `asyncio.CancelledError` is never taken for the failure of a component.

### Deprecated

- `ctx.plugin()`: use `ctx.use()`.
- `EventEmitter.parallel()`, `serial()` and `waterfall()`: use `emit_async()`, `bail_async()` and `cascade()`.
- The global events of a context (`ctx.on()`, `ctx.once()`, `ctx.emit()`, …) and the `internal/*` events are deprecated. They remain as forwards, to `ctx._events` and to the host that dispatches each internal event.

### Removed

- `is_bailed()`. A listener bails with any value other than `None` instead.
- `CordisError`, `EffectMeta`, `resolve_config()`, `DisposableList`, `DispatchMode` and `EventsService` with its `dispatch()`.
- `RegistryService` and the module `cordis.registry`, replaced by `ComponentRegistry` in `cordis.component`; `ReflectService`, replaced by `ServiceRegistry`. `ctx.registry`, `ctx.reflect` and `ctx.events` are gone with them, and so are `ctx.accessor()` and `ctx.mixin()`: the service registry keeps both, as `ctx._services.accessor()` and `ctx._services.mixin()`.
- `Fiber.await_()`: write `await fiber`.
- The boolean shorthand of `prepend` in `on()` and `once()`: pass an `EventOptions`.
- `default_formatters`, `c16` and `c256` are no longer public names of `cordis.logger`.

### Fixed

- `locate()` looped forever when the context of an access isolated a service other than the one looked up.
- A component raising a `BaseException` that is not an `Exception` left its fiber loading forever.

## [0.1.0rc1] - 2026-11-29

### Added

- Initial release: a Python port of [`cordiverse/cordis`](https://github.com/cordiverse/cordis).
