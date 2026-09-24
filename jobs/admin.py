from __future__ import annotations

from django.contrib import admin

from .models import CrawlJob, CrawlJobCategory

_PHASE_TASK_NAMES = {
    CrawlJob.PHASE_DISCOVER: "jobs.run_discover_job",
    CrawlJob.PHASE_LISTING: "jobs.run_listing_job",
    CrawlJob.PHASE_PDP: "jobs.run_pdp_job",
}


class CrawlJobCategoryInline(admin.TabularInline):
    model = CrawlJobCategory
    extra = 0
    can_delete = False
    fields = ["category", "status", "pages_scraped", "products_seen", "history_rows",
              "error", "started_at", "finished_at"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(CrawlJob)
class CrawlJobAdmin(admin.ModelAdmin):
    """Creating a CrawlJob here IS how you launch a crawl: pick a store,
    a phase, and a scope, hit Save, and it's dispatched to Celery."""

    list_display = ["id", "store", "phase", "scope", "status", "progress_display",
                     "triggered_by", "created_at", "finished_at"]
    list_filter = ["store", "phase", "scope", "status", "triggered_by"]
    autocomplete_fields = ["store"]
    filter_horizontal = ["categories"]
    inlines = [CrawlJobCategoryInline]

    def get_readonly_fields(self, request, obj=None):
        base = ["status", "categories_total", "categories_done", "categories_failed",
                "error_summary", "triggered_by", "created_at", "started_at", "finished_at"]
        if obj is not None:
            # Once a job exists its scope/target shouldn't change under a running task.
            base += ["store", "phase", "scope", "categories", "rescrape"]
        return base

    def save_model(self, request, obj, form, change):
        obj._is_new_job = not change
        if obj._is_new_job:
            obj.triggered_by = CrawlJob.TRIGGER_MANUAL
        super().save_model(request, obj, form, change)

    def save_related(self, request, form, formsets, change):
        # Runs AFTER save_model, so the 'categories' m2m (scope='selected')
        # is already attached before we hand the job to Celery.
        super().save_related(request, form, formsets, change)
        obj = form.instance
        if getattr(obj, "_is_new_job", False):
            from .tasks import _PHASE_TASKS

            _PHASE_TASKS[obj.phase].delay(obj.pk)
            self.message_user(request, f"Crawl job #{obj.pk} queued ({obj.get_phase_display()}).")
