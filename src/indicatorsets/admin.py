from django.conf import settings
from django.contrib import admin
from django.urls import path
from import_export.admin import ImportExportModelAdmin

from base.models import Geography, Pathogen, SeverityPyramidRung
from base.utils import download_source_file, import_data
from indicatorsets.models import (
    ColumnDescription,
    FilterDescription,
    IndicatorSet,
    MetadataImportRun,
    OriginalDataProvider,
)
from indicatorsets.metadata_import import split_failure_sections, run_sections
from indicatorsets.resources import (
    IndicatorSetResource,
    ColumnDescriptionResource,
    FilterDescriptionResource,
)


# Register your models here.
@admin.register(IndicatorSet)
class IndicatorSetAdmin(ImportExportModelAdmin):
    """
    Admin interface for the IndicatorSet model.
    """

    resource_class = IndicatorSetResource
    list_display = (
        "name",
        "short_name",
        "description",
        "kind",
        "maintainer_name",
        "maintainer_email",
        "original_data_provider",
        "origin_datasource",
        "language",
    )
    search_fields = ("name", "short_name", "description")
    ordering = ["name"]
    list_filter = ("kind", "original_data_provider")

    change_list_template = "admin/indicatorsets/indicator_set_changelist.html"

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """
        Filter geographic_levels field to show only a subset of Geography objects.
        Modify the filter criteria as needed.
        """
        if db_field.name == "geographic_levels":
            # Filter to show only geographies used in indicatorsets
            # You can modify this filter to show a different subset
            kwargs["queryset"] = Geography.objects.filter(
                used_in="indicatorsets"
            ).order_by("display_order_number")
        if db_field.name == "pathogens":
            # Filter to show only geographies used in indicatorsets
            # You can modify this filter to show a different subset
            kwargs["queryset"] = Pathogen.objects.filter(
                used_in="indicatorsets"
            ).order_by("display_order_number")
        if db_field.name == "severity_pyramid_rungs":
            # Filter to show only geographies used in indicatorsets
            # You can modify this filter to show a different subset
            kwargs["queryset"] = SeverityPyramidRung.objects.filter(
                used_in="indicatorsets"
            ).order_by("display_order_number")
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "import-from-spreadsheet",
                self.admin_site.admin_view(self.import_from_spreadsheet),
                name="import_indicatorsets",
            ),
            path(
                "download-source-file",
                self.admin_site.admin_view(self.download_indicator_set),
                name="download_indicator_set",
            ),
        ]
        return custom_urls + urls

    def import_from_spreadsheet(self, request):
        from indicatorsets.metadata_import import import_metadata_from_admin

        return import_metadata_from_admin(self, request)

    def download_indicator_set(self, request):
        return download_source_file(
            self,
            request,
            settings.SPREADSHEET_URLS["indicator_sets"],
            "Indicator_Sets.csv",
        )


@admin.register(FilterDescription)
class FilterDescriptionAdmin(ImportExportModelAdmin):
    """
    Admin interface for the FilterDescription model.
    """

    resource_class = FilterDescriptionResource

    list_display = ("name", "description")
    search_fields = ("name", "description")
    ordering = ["name"]
    list_filter = ["name"]
    list_editable = ("description",)

    change_list_template = "admin/indicatorsets/filter_description_changelist.html"

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "import-from-spreadsheet",
                self.admin_site.admin_view(self.import_from_spreadsheet),
                name="import_filter_descriptions",
            ),
            path(
                "download-source-file",
                self.admin_site.admin_view(self.download_filter_descriptions),
                name="download_filter_descriptions",
            ),
        ]
        return custom_urls + urls

    def import_from_spreadsheet(self, request):
        return import_data(
            self,
            request,
            FilterDescriptionResource,
            settings.SPREADSHEET_URLS["filter_descriptions"],
        )

    def download_filter_descriptions(self, request):
        return download_source_file(
            self,
            request,
            settings.SPREADSHEET_URLS["filter_descriptions"],
            "Indicator_Sets_Table_Filter_Descriptions.csv",
        )


@admin.register(ColumnDescription)
class ColumnDescriptionAdmin(ImportExportModelAdmin):
    """
    Admin interface for the ColumnDescription model.
    """

    resource_class = ColumnDescriptionResource

    list_display = ("name", "description")
    search_fields = ("name", "description")
    ordering = ["name"]
    list_filter = ["name"]
    list_editable = ("description",)

    change_list_template = "admin/indicatorsets/column_description_changelist.html"

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "import-from-spreadsheet",
                self.admin_site.admin_view(self.import_from_spreadsheet),
                name="import_column_descriptions",
            ),
            path(
                "download-source-file",
                self.admin_site.admin_view(self.download_column_descriptions),
                name="download_column_descriptions",
            ),
        ]
        return custom_urls + urls

    def import_from_spreadsheet(self, request):
        return import_data(
            self,
            request,
            ColumnDescriptionResource,
            settings.SPREADSHEET_URLS["column_descriptions"],
        )

    def download_column_descriptions(self, request):
        return download_source_file(
            self,
            request,
            settings.SPREADSHEET_URLS["column_descriptions"],
            "Indicator_Sets_Table_Column_Descriptions.csv",
        )


@admin.register(OriginalDataProvider)
class OriginalDataProviderAdmin(admin.ModelAdmin):
    """
    Admin interface for the OriginalDataProvider model.
    """

    list_display = ("name", "group", "display_order")
    search_fields = ("name", "group")
    ordering = ["name"]
    list_filter = ["group"]
    list_editable = ("display_order",)
    list_per_page = 50


@admin.register(MetadataImportRun)
class MetadataImportRunAdmin(admin.ModelAdmin):
    """Read-only history of spreadsheet metadata imports."""

    list_display = ("__str__", "started_at", "source", "triggered_by", "status", "warning_count")
    list_filter = ("status", "source")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def change_view(self, request, object_id, form_url="", extra_context=None):
        obj = self.get_object(request, object_id)
        extra_context = extra_context or {}
        if obj is not None:
            if obj.status == MetadataImportRun.Status.FAILED:
                (
                    extra_context["failure_sections"],
                    extra_context["sections"],
                ) = split_failure_sections(obj)
            else:
                extra_context["sections"] = run_sections(obj)
            extra_context["tab_rows"] = [
                {**t, "warnings": sum(w["tab"] == t["tab"] for w in obj.warnings)}
                for t in obj.tabs
            ]
        return super().change_view(request, object_id, form_url, extra_context)
