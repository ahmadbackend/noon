from django.apps import AppConfig


class NoonCrawlerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "crawlers.noon"
    label = "crawlers_noon"
    verbose_name = "Crawler: noon.com"

    def ready(self) -> None:
        from crawlers.registry import register_crawler

        from .crawler import NoonCrawler
        register_crawler(NoonCrawler)
