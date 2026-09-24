from __future__ import annotations

from django.db import models

from catalog.models import Category, Store


class CrawlJob(models.Model):
    PHASE_DISCOVER = "discover"
    PHASE_LISTING = "listing"
    PHASE_PDP = "pdp"
    PHASE_CHOICES = [
        (PHASE_DISCOVER, "Discover categories"),
        (PHASE_LISTING, "Scrape product listings"),
        (PHASE_PDP, "Enrich product details (PDP)"),
    ]

    SCOPE_FULL = "full"
    SCOPE_MONITORED = "monitored"
    SCOPE_SELECTED = "selected"
    SCOPE_CHOICES = [
        (SCOPE_FULL, "All eligible categories"),
        (SCOPE_MONITORED, "Monitored categories only"),
        (SCOPE_SELECTED, "Selected categories (pick below)"),
    ]

    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_SUCCEEDED = "succeeded"
    STATUS_FAILED = "failed"
    STATUS_PARTIAL = "partial"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_SUCCEEDED, "Succeeded"),
        (STATUS_FAILED, "Failed"),
        (STATUS_PARTIAL, "Partial (some categories failed)"),
    ]

    TRIGGER_MANUAL = "manual"
    TRIGGER_SCHEDULED = "scheduled"
    TRIGGER_CHOICES = [
        (TRIGGER_MANUAL, "Manual (admin)"),
        (TRIGGER_SCHEDULED, "Scheduled"),
    ]

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="crawl_jobs")
    phase = models.CharField(max_length=16, choices=PHASE_CHOICES, default=PHASE_LISTING)
    scope = models.CharField(
        max_length=16, choices=SCOPE_CHOICES, default=SCOPE_FULL, blank=True,
        help_text="Ignored for the 'discover' phase. 'Monitored' is the usual choice for "
                   "a recurring price-check schedule.",
    )
    categories = models.ManyToManyField(
        Category, blank=True,
        help_text="Only used when scope = 'selected'.",
    )
    rescrape = models.BooleanField(
        default=False,
        help_text="Listing phase: re-fetch every page from 1 even if a category was already "
                   "fully paged before. Leave OFF for one-time bulk collection; a scheduled "
                   "'monitored' price-check job should turn this ON so it re-reads prices "
                   "every run instead of skipping already-paged categories.",
    )

    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    triggered_by = models.CharField(max_length=16, choices=TRIGGER_CHOICES, default=TRIGGER_MANUAL)

    categories_total = models.IntegerField(default=0)
    categories_done = models.IntegerField(default=0)
    categories_failed = models.IntegerField(default=0)
    error_summary = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.store.slug} / {self.get_phase_display()} / {self.get_scope_display()} #{self.pk}"

    @property
    def progress_display(self) -> str:
        return f"{self.categories_done}/{self.categories_total} done, {self.categories_failed} failed"


class CrawlJobCategory(models.Model):
    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_SUCCEEDED = "succeeded"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_SUCCEEDED, "Succeeded"),
        (STATUS_FAILED, "Failed"),
    ]

    job = models.ForeignKey(CrawlJob, on_delete=models.CASCADE, related_name="category_runs")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="job_runs")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    pages_scraped = models.IntegerField(default=0)
    products_seen = models.IntegerField(default=0)
    history_rows = models.IntegerField(default=0)
    error = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["job", "category"], name="uq_job_category"),
        ]

    def __str__(self) -> str:
        return f"job#{self.job_id} / {self.category.code} ({self.status})"
