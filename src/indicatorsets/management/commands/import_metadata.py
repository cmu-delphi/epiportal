"""Import every tab of the metadata sheet, atomically.

Same run as the admin's "Import all metadata from spreadsheet" button, for use
from a shell or a scheduled job. Any failure rolls the whole import back and
exits non-zero. Every run is saved and can be read on the admin's import page.
"""

from django.core.management.base import BaseCommand, CommandError

from indicatorsets.metadata_import import (
    format_run,
    format_warning_lines,
    record_metadata_import,
)
from indicatorsets.models import MetadataImportRun


class Command(BaseCommand):
    help = "Import all tabs of the metadata sheet in one atomic run."

    def handle(self, *args, **options):
        run = record_metadata_import(source=MetadataImportRun.Source.COMMAND)

        if run.status == MetadataImportRun.Status.FAILED:
            for line in format_warning_lines(run):
                self.stdout.write(self.style.WARNING(line))
            raise CommandError(f"{run.error}\nSaved as metadata import #{run.pk}")

        warnings = set(format_warning_lines(run))
        for line in format_run(run):
            self.stdout.write(self.style.WARNING(line) if line in warnings else line)
