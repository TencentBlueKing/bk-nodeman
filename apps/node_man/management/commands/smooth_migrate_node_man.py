# -*- coding: utf-8 -*-

from __future__ import annotations

import datetime
import textwrap

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

APP_LABEL = "node_man"

OLD_MIGRATIONS = [
    "0085_alter_subscription_node_type",
    "0086_add_agent_config_plugin_ipc_and_alarm_event_data_id",
    "0087_update_ap_regionid_cityid",
    "0088_merge_20250918_1506",
]

BASELINE_MIGRATION = "0084_update_isp_and_accesspoint_regionid_cityid"
TENANT_ID_MIGRATION = "0085_cloud_tenant_id_host_tenant_id_job_tenant_id_and_more"
DDL_TARGET_MIGRATION = "0086_bizeventdataidmap"
REGION_DATA_MIGRATION = "0087_update_ap_regionid_cityid"
AGENT_CONFIG_MIGRATION = "0088_add_agent_config_plugin_ipc_and_alarm_event_data_id"

TENANT_ID_TABLES = [
    "node_man_cloud",
    "node_man_host",
    "node_man_job",
    "node_man_pluginresourcepolicy",
    "node_man_processstatus",
    "node_man_subscription",
]


class Command(BaseCommand):
    help = "Smoothly repair legacy node_man migration history before running migrate."

    def create_parser(self, prog_name, subcommand, **kwargs):
        parser = super().create_parser(prog_name, subcommand, **kwargs)
        parser.formatter_class = lambda prog: __import__("argparse").RawDescriptionHelpFormatter(prog)
        parser.description = textwrap.dedent(
            """
            Smoothly upgrade node_man migrations when database has records from
            an incompatible branch.

            This command should be executed before `manage.py migrate`.

            Usage:

                python manage.py smooth_migrate_node_man

                python manage.py smooth_migrate_node_man --dry-run

                python manage.py smooth_migrate_node_man \
                    --force-agent-config-fake
            """
        )
        return parser

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Only print what would be done, do not change database or run migrate.",
        )
        parser.add_argument(
            "--skip-backup",
            action="store_true",
            help="Skip creating a backup table for django_migrations.",
        )
        parser.add_argument(
            "--force-agent-config-fake",
            action="store_true",
            help=(
                "Fake 0088_add_agent_config_plugin_ipc_and_alarm_event_data_id instead "
                "of really executing it. Use only when agent_config is already repaired."
            ),
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        skip_backup = options["skip_backup"]
        force_agent_config_fake = options["force_agent_config_fake"]

        if not self._table_exists("django_migrations"):
            self.stdout.write(
                self.style.SUCCESS(
                    "django_migrations table does not exist. This looks like a fresh deployment, "
                    "skip smooth repair."
                )
            )
            return

        applied = self._get_applied_migrations()
        self.stdout.write("Current node_man applied migrations after 0084:")
        for name in sorted(applied):
            if name >= BASELINE_MIGRATION:
                self.stdout.write(f"  - {name}")

        if BASELINE_MIGRATION not in applied:
            if not any(name in applied for name in OLD_MIGRATIONS):
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Baseline migration {BASELINE_MIGRATION} is not applied and no legacy migration "
                        "history was found. This looks like a fresh database, skip smooth repair."
                    )
                )
                return
            raise CommandError(
                f"Baseline migration {BASELINE_MIGRATION} is not applied, but legacy migration history "
                "was found. This repair command only supports databases already migrated to 0084 or later."
            )

        if dry_run:
            self.stdout.write(self.style.WARNING("Dry-run mode: no database changes will be made."))



        applied = self._get_applied_migrations()
        current_chain = [
            BASELINE_MIGRATION,
            TENANT_ID_MIGRATION,
            DDL_TARGET_MIGRATION,
            REGION_DATA_MIGRATION,
            AGENT_CONFIG_MIGRATION,
            "0089_gseplugindesc_tenant_id_packages_tenant_id",
            "0090_alter_subscription_node_type",
            "0091_gseplugindesc_name_tenant_unique",
            "0092_pluginconfigtemplate_tenant_id",
            "0093_proccontrol_tenant_id",
        ]
        if all(name in applied for name in current_chain):
            self.stdout.write(self.style.SUCCESS("Current node_man migration chain is consistent, skip smooth repair."))
            return

        legacy_applied = [name for name in OLD_MIGRATIONS if name in applied]
        if legacy_applied:
            if not skip_backup and not dry_run:
                backup_table = self._backup_django_migrations()
                self.stdout.write(self.style.SUCCESS(f"Backed up django_migrations to {backup_table}."))

            if not dry_run:
                with transaction.atomic(using="default"):
                    deleted = self._delete_migration_records(legacy_applied)
                self.stdout.write(self.style.SUCCESS(f"Deleted legacy migration records: {deleted}"))
            else:
                self.stdout.write(f"Would delete legacy migration records: {legacy_applied}")
        else:
            self.stdout.write("No legacy node_man migration history found.")

        # Fake all current migrations up to baseline so current graph can be loaded cleanly.
        self._run_migrate_until_applied(
            target=BASELINE_MIGRATION,
            fake=True,
            dry_run=dry_run,
        )

        self._repair_tenant_id_migration(dry_run=dry_run)

        # 0086 creates BizEventDataIdMap. If the table already exists from a partially
        # applied migration, fake it instead of running duplicate DDL.
        self._run_migrate_until_applied(
            target=DDL_TARGET_MIGRATION,
            fake=self._table_exists("node_man_bizeventdataidmap"),
            dry_run=dry_run,
        )

        if not dry_run and not self._table_exists("node_man_bizeventdataidmap"):
            raise CommandError(
                "node_man_bizeventdataidmap still does not exist after running migration "
                f"{DDL_TARGET_MIGRATION}. Please check migration logs."
            )

        # 0087 only updates AccessPoint.region_id/city_id. Legacy branch has already
        # executed the same data change, so fake it by default.
        self._run_migrate_until_applied(
            target=REGION_DATA_MIGRATION,
            fake=True,
            dry_run=dry_run,
        )

        # 0088 repairs agent_config. Legacy merge migration does not imply this was
        # executed, so run it by default unless operator explicitly marks it as done.
        self._run_migrate_until_applied(
            target=AGENT_CONFIG_MIGRATION,
            fake=force_agent_config_fake,
            dry_run=dry_run,
        )

        self.stdout.write(
            self.style.SUCCESS(
                "Migration history has been repaired. Now run: python manage.py migrate"
            )
        )



    def _get_applied_migrations(self) -> set[str]:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT name FROM django_migrations WHERE app = %s ORDER BY id",
                [APP_LABEL],
            )
            return {row[0] for row in cursor.fetchall()}

    def _table_exists(self, table_name: str) -> bool:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = %s LIMIT 1",
                [table_name],
            )
            return cursor.fetchone() is not None

    def _column_exists(self, table_name: str, column_name: str) -> bool:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = DATABASE() AND table_name = %s AND column_name = %s LIMIT 1",
                [table_name, column_name],
            )
            return cursor.fetchone() is not None

    def _repair_tenant_id_migration(self, dry_run: bool):
        applied = self._get_applied_migrations()
        if TENANT_ID_MIGRATION in applied:
            self.stdout.write(f"{TENANT_ID_MIGRATION} is already applied, skip tenant_id repair.")
            return

        existing_tables = [table for table in TENANT_ID_TABLES if self._column_exists(table, "tenant_id")]
        missing_tables = [table for table in TENANT_ID_TABLES if table not in existing_tables]
        self.stdout.write(f"Tables with tenant_id: {existing_tables}")
        self.stdout.write(f"Tables missing tenant_id: {missing_tables}")

        if not missing_tables:
            self.stdout.write("All tenant_id columns already exist, fake 0085 instead of running duplicate DDL.")
            self._run_migrate_until_applied(target=TENANT_ID_MIGRATION, fake=True, dry_run=dry_run)
            return

        if existing_tables:
            if dry_run:
                self.stdout.write(
                    f"Would add tenant_id column to partial tables: {missing_tables} and fake {TENANT_ID_MIGRATION}."
                )
                return
            with transaction.atomic(using="default"):
                with connection.cursor() as cursor:
                    for table_name in missing_tables:
                        index_name = f"{table_name}_tenant_id_7c1e3b_idx"
                        cursor.execute(
                            f"ALTER TABLE `{table_name}` "
                            f"ADD COLUMN `tenant_id` varchar(64) NULL DEFAULT 'default', "
                            f"ADD INDEX `{index_name}` (`tenant_id`)"
                        )
            self.stdout.write(self.style.SUCCESS(f"Added tenant_id columns to: {missing_tables}"))
            self._run_migrate_until_applied(target=TENANT_ID_MIGRATION, fake=True, dry_run=dry_run)
            return

        self.stdout.write("No tenant_id columns found, run 0085 normally.")
        self._run_migrate_until_applied(target=TENANT_ID_MIGRATION, fake=False, dry_run=dry_run)

    def _backup_django_migrations(self) -> str:
        suffix = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
        backup_table = f"django_migrations_bak_{suffix}"
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE TABLE {backup_table} AS SELECT * FROM django_migrations")
        return backup_table

    def _delete_migration_records(self, names: list[str]) -> int:
        if not names:
            return 0
        placeholders = ", ".join(["%s"] * len(names))
        with connection.cursor() as cursor:
            cursor.execute(
                f"DELETE FROM django_migrations WHERE app = %s AND name IN ({placeholders})",
                [APP_LABEL, *names],
            )
            return cursor.rowcount

    def _run_migrate_until_applied(self, target: str, fake: bool, dry_run: bool):
        applied = self._get_applied_migrations()
        if target in applied:
            self.stdout.write(f"{target} is already applied, skip.")
            return
        self._run_migrate(target=target, fake=fake, dry_run=dry_run)
        if not dry_run and target not in self._get_applied_migrations():
            raise CommandError(f"{target} was not marked as applied after migrate.")

    def _run_migrate(self, target: str, fake: bool, dry_run: bool):
        action = "Fake" if fake else "Run"
        if dry_run:
            self.stdout.write(f"Would {action.lower()} migrate {APP_LABEL} {target}.")
            return

        self.stdout.write(f"{action} migrate {APP_LABEL} {target}.")
        call_command(
            "migrate",
            APP_LABEL,
            target,
            fake=fake,
            verbosity=1,
            interactive=False,
        )
