# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/2.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Removed

- `is_bailed()`. A listener bails with any value other than `None` instead.

### Changed

- Follow upstream cordis `60f62e3`. `ctx.use()`, `ctx.plugin()` and `ctx.inject()` return an awaitable fiber that resolves to the instance of a class component and to `None` otherwise; `Fiber.await_()` is deprecated in favour of `await fiber` and `Fiber.then()`.
- A fiber takes `update()` calls while it runs: an update resolves once its config is applied, later updates supersede earlier ones, and the services of the fiber stay available while it is `UPDATING`.
- `Fiber.restart()` returns immediately; await the fiber to wait for the restart.
- `ctx.emit()` runs every listener and raises the synchronous failures together. The asynchronous failure of a listener is logged with the context that registered it.
- The logger keeps working on values it cannot inspect and on failing exporters, and logs an error together with its cause and an aggregate by its members.
- A cancellation such as `asyncio.CancelledError` is never taken for the failure of a component.

### Fixed

- `locate()` looped forever when the context of an access isolated a service other than the one looked up.
- A component raising a `BaseException` that is not an `Exception` left its fiber loading forever.

## [0.1.0rc1] - 2026-11-29

### Added

- Initial release: a Python port of [`cordiverse/cordis`](https://github.com/cordiverse/cordis).
