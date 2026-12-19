from kitsune.foundation import ServiceProvider


class AppServiceProvider(ServiceProvider):
    def register(self) -> None:
        from app.services.session import ConsoleSessionManager

        self.app.singleton("session", lambda app: ConsoleSessionManager(app))

    def boot(self) -> None:
        """Bootstrap application services: gates, rate limiters, view composers..."""
