from django.conf import settings
from django.db import models


KIND_CHOICES = (
    ("delphi", "Delphi"),
    ("non_delphi", "Non-Delphi"),
    ("us_states", "US States"),
)

ORIGINAL_DATA_PROVIDER_GROUP_CHOICES = (
    ("us_government", "U.S. Government"),
    ("us_states", "U.S. States"),
    ("individual", "Individual providers"),
)

class OriginalDataProvider(models.Model):
    name = models.CharField(verbose_name="Name", max_length=255, unique=True)
    group = models.CharField(verbose_name="Group", max_length=32, choices=ORIGINAL_DATA_PROVIDER_GROUP_CHOICES, default="individual")
    display_order = models.IntegerField(verbose_name="Display Order", default=0)


    class Meta:
        verbose_name = "Original Data Provider"
        verbose_name_plural = "Original Data Providers"
        ordering = ["display_order"]
        indexes = [
            models.Index(fields=["name"], name="data_provider_name_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["name", "group"], name="unique_data_provider_name_group"),
        ]
    def __str__(self):
        return self.name

    @classmethod
    def get_all_providers_as_dict(cls):
        providers = cls.objects.values("name", "group")
        return {provider["name"]: provider["group"] for provider in providers}


class IndicatorSet(models.Model):

    name: models.CharField = models.CharField(
        verbose_name="Name", max_length=255, unique=True
    )
    short_name: models.CharField = models.CharField(
        verbose_name="Short Name", max_length=255, blank=True
    )
    description: models.TextField = models.TextField(
        verbose_name="Description", blank=True
    )
    maintainer_name: models.CharField = models.CharField(
        verbose_name="Maintainer Name", max_length=255, blank=True
    )
    maintainer_email: models.CharField = models.CharField(
        verbose_name="Maintainer Email", max_length=255, blank=True
    )
    original_data_provider: models.ForeignKey = models.ForeignKey(
        "indicatorsets.OriginalDataProvider",
        related_name="indicator_sets",
        verbose_name="Original Data Provider",
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        help_text="Original data provider of the Indicator Set",
    )
    epidata_endpoint: models.CharField = models.CharField(
        verbose_name="Epidata Endpoint",
        max_length=255,
        blank=True,
        help_text="Epidata endpoint for the Indicator Set",
    )
    language: models.CharField = models.CharField(
        verbose_name="Language",
        max_length=255,
        blank=True,
        help_text="Language of the Indicator Set",
    )
    origin_datasource: models.TextField = models.TextField(
        verbose_name="Origin Data Source",
        blank=True,
        help_text="Origin data source of the Indicator Set",
    )
    pathogens: models.ManyToManyField = models.ManyToManyField(
        "base.Pathogen",
        related_name="indicator_sets",
        verbose_name="Pathogens",
        blank=True,
        help_text="Pathogens included in the Indicator Set",
    )
    data_type: models.CharField = models.CharField(
        verbose_name="Data Type",
        max_length=255,
        blank=True,
        help_text="Type of data in the Indicator Set",
    )
    geographic_scope: models.ForeignKey = models.ForeignKey(
        "base.GeographicScope",
        related_name="indicator_sets",
        verbose_name="Geographic Scope",
        blank=True,
        null=True,
        on_delete=models.RESTRICT,
        help_text="Geographic scope of the Indicator Set",
    )
    geographic_levels: models.ManyToManyField = models.ManyToManyField(
        "base.Geography",
        related_name="indicator_sets",
        verbose_name="Available Geographies",
        blank=True,
        help_text="Geographies available in the Indicator Set",
    )
    preprocessing_description: models.TextField = models.TextField(
        verbose_name="Preprocessing Description",
        blank=True,
        help_text="Description of preprocessing steps applied to the data",
    )
    temporal_scope_start: models.CharField = models.CharField(
        verbose_name="Temporal Scope Start",
        max_length=255,
        blank=True,
        help_text="Start date of the temporal scope of the Indicator Set",
    )
    temporal_scope_end: models.CharField = models.CharField(
        verbose_name="Temporal Scope End",
        max_length=255,
        blank=True,
        help_text="End date of the temporal scope of the Indicator Set",
    )
    ongoing: models.BooleanField = models.BooleanField(
        verbose_name="Ongoing",
        default=False,
        help_text="Indicates if the Indicator Set is still being updated",
    )
    temporal_granularity: models.CharField = models.CharField(
        verbose_name="Temporal Granularity",
        max_length=255,
        blank=True,
        help_text="Granularity of the temporal data in the Indicator Set",
    )
    reporting_cadence: models.CharField = models.CharField(
        verbose_name="Reporting Cadence",
        max_length=255,
        blank=True,
        help_text="Frequency of data reporting in the Indicator Set",
    )
    reporting_lag: models.CharField = models.CharField(
        verbose_name="Reporting Lag",
        max_length=255,
        blank=True,
        help_text="Lag time between data collection and reporting",
    )
    revision_cadence: models.CharField = models.CharField(
        verbose_name="Revision Cadence",
        max_length=255,
        blank=True,
        help_text="Frequency of data revision in the Indicator Set",
    )
    demographic_scope: models.CharField = models.CharField(
        verbose_name="Demographic Scope",
        max_length=255,
        blank=True,
        help_text="Demographic scope of the Indicator Set",
    )
    demographic_granularity: models.CharField = models.CharField(
        verbose_name="Demographic Granularity",
        max_length=255,
        blank=True,
        help_text="Granularity of the demographic data in the Indicator Set",
    )
    severity_pyramid_rungs: models.ManyToManyField = models.ManyToManyField(
        "base.SeverityPyramidRung",
        related_name="indicator_sets",
        verbose_name="Severity Pyramid Rungs",
        blank=True,
        help_text="Severity pyramid rungs of the Indicator Set",
    )
    censoring: models.CharField = models.CharField(
        verbose_name="Censoring",
        max_length=255,
        blank=True,
        help_text="Censoring information of the Indicator Set",
    )
    missingness: models.TextField = models.TextField(
        verbose_name="Missingness",
        blank=True,
        help_text="Missingness information of the Indicator Set",
    )
    dua_required: models.BooleanField = models.BooleanField(
        verbose_name="Data Use Agreement Required",
        default=False,
        help_text="Indicates if a data use agreement is required for the Indicator Set",
    )
    license: models.CharField = models.CharField(
        verbose_name="License",
        max_length=255,
        blank=True,
        help_text="License information of the Indicator Set",
    )
    dataset_location: models.CharField = models.CharField(
        verbose_name="Dataset Location",
        max_length=255,
        blank=True,
        help_text="Location of the dataset for the Indicator Set",
    )
    documentation_link: models.CharField = models.CharField(
        verbose_name="Documentation Link",
        max_length=500,
        blank=True,
        help_text="Link to the documentation for the Indicator Set",
    )

    kind: models.CharField = models.CharField(
        verbose_name="Kind",
        max_length=32,
        choices=KIND_CHOICES,
        default="delphi",
        help_text="Who hosts the Indicator Set",
    )

    external_source_link: models.CharField = models.CharField(
        verbose_name="External Source Link",
        max_length=500,
        blank=True,
        help_text="Link to the external source for the Indicator Set",
    )

    class Meta:
        verbose_name = "Indicator Set"
        verbose_name_plural = "Indicator Sets"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["name"], name="indicator_set_name_idx"),
        ]

    def __str__(self):
        return self.name


class FilterDescription(models.Model):

    name = models.CharField(verbose_name="Name", max_length=255, unique=True)
    description: models.TextField = models.TextField(
        verbose_name="Description", blank=True
    )

    class Meta:
        verbose_name = "Filter Description"
        verbose_name_plural = "Filter Descriptions"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["name"], name="filter_description_name_idx"),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def get_all_descriptions_as_dict(cls):
        descriptions = cls.objects.values("name", "description")
        return {desc["name"]: desc["description"] for desc in descriptions}


class ColumnDescription(models.Model):

    name: models.CharField = models.CharField(
        verbose_name="Name", max_length=255, unique=True
    )
    description: models.TextField = models.TextField(
        verbose_name="Description", blank=True
    )

    class Meta:
        verbose_name = "Column Description"
        verbose_name_plural = "Column Descriptions"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["name"], name="column_description_name_idx"),
        ]

    def __str__(self):
        return self.name

    @classmethod
    def get_all_descriptions_as_dict(cls):
        descriptions = cls.objects.values("name", "description")
        return {desc["name"]: desc["description"] for desc in descriptions}


class MetadataImportRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    class Source(models.TextChoices):
        ADMIN = "admin", "Admin"
        COMMAND = "command", "Command"

    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    source = models.CharField(max_length=16, choices=Source.choices)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.RUNNING
    )
    error = models.TextField(blank=True)
    tabs = models.JSONField(default=list)
    warnings = models.JSONField(default=list)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"Metadata import #{self.pk}"

    @property
    def warning_count(self) -> int:
        return len(self.warnings)
