from django.apps import AppConfig


class SubscriptionsConfig(AppConfig):
    name = "apps.subscriptions"
    label = "subscriptions"
    verbose_name = "Subscriptions and entitlements"

    def ready(self) -> None:
        from . import catalogue

        catalogue.load()
