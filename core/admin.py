from django.contrib import admin

from .models import (
    Attachment, AuditEvent, ExportRecord, LogEntry, NotificationLog, Profile, Project, SiteConfig, Task,
)


class TaskInline(admin.TabularInline):
    model = Task
    extra = 0
    fields = ["title", "assignee", "status", "due_date", "priority"]


class LogInline(admin.StackedInline):
    model = LogEntry
    extra = 0
    fields = ["kind", "text", "author", "created_at"]


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ["title", "code", "area", "owner", "status", "priority", "due_date"]
    list_filter = ["status", "priority", "area", "owner"]
    search_fields = ["title", "code", "description"]
    filter_horizontal = ["members"]
    inlines = [TaskInline, LogInline]


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ["title", "project", "assignee", "status", "due_date"]
    list_filter = ["status", "assignee"]
    search_fields = ["title", "project__title"]


admin.site.register(LogEntry)
admin.site.register(Attachment)
admin.site.register(Profile)
admin.site.register(NotificationLog)


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Sola lettura: gli eventi della timeline non si modificano."""
    list_display = ["created_at", "project_label", "user_label", "message"]
    list_filter = ["action"]
    search_fields = ["message", "project_label", "user_label"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ExportRecord)
class ExportRecordAdmin(AuditEventAdmin):
    list_display = ["pk", "created_at", "project_label", "user_label", "pdf_sha256"]
    list_filter = []
    search_fields = ["project_label", "pdf_sha256"]


@admin.register(SiteConfig)
class SiteConfigAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
