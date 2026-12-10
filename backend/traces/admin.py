from django.contrib import admin

from .models import Project, ProjectMembership, Run, Step


class MembershipInline(admin.TabularInline):
    model = ProjectMembership
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "api_key", "created_at")
    inlines = [MembershipInline]


class StepInline(admin.TabularInline):
    model = Step
    extra = 0
    fields = ("index", "kind", "name", "duration_ms", "error")
    readonly_fields = fields
    can_delete = False


@admin.register(Run)
class RunAdmin(admin.ModelAdmin):
    list_display = ("name", "project", "status", "started_at", "ended_at")
    list_filter = ("status", "project")
    inlines = [StepInline]
