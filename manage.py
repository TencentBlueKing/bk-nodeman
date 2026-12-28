#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-节点管理(BlueKing-BK-NODEMAN) available.
Copyright (C) 2017-2022 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import os
import sys


def _skip_smooth_migrate_on_fresh_db() -> bool:
    """Detect a fresh database before django.setup() so AppConfig.ready() never runs.

    AppConfig.ready() hooks in pipeline / apps.node_man query tables that do not
    exist yet on a fresh install. They catch the errors and only log them, but the
    noise can be avoided entirely by checking django_migrations with a lightweight
    connection before loading the Django app registry.
    """
    from django.conf import settings

    db = settings.DATABASES["default"]
    import pymysql

    conn = pymysql.connect(
        host=db["HOST"],
        port=int(db.get("PORT") or 3306),
        user=db["USER"],
        password=db["PASSWORD"],
        database=db["NAME"],
        charset=db.get("OPTIONS", {}).get("charset", "utf8mb4"),
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = 'django_migrations' LIMIT 1"
            )
            return cursor.fetchone() is None
    finally:
        conn.close()


if __name__ == "__main__":

    # if ('celery' in sys.argv) and ('worker' in sys.argv):
    #     sys.argv = [word for word in sys.argv if "autoscale" not in word] + \
    #                ["-P", "eventlet", "-c", "100"]
    #     from eventlet import monkey_patch
    #
    #     monkey_patch()
    #
    #     if ("beat" not in sys.argv) and ("celerybeat" not in sys.argv) and ("backend" not in sys.argv):
    #         try:
    #             Popen("/cache/.bk/env/bin/python /data/app/code/manage.py celery worker -Q backend".split())
    #         except Exception:
    #             pass

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")
    from django.core.management import execute_from_command_line

    # On a fresh install, skip smooth_migrate_node_man before django.setup() so
    # no AppConfig.ready() DB-init hooks or migration lock are triggered at all.
    if len(sys.argv) > 1 and sys.argv[1] == "smooth_migrate_node_man":
        try:
            if _skip_smooth_migrate_on_fresh_db():
                print("django_migrations table does not exist. This looks like a fresh deployment, skip smooth repair.")
                sys.exit(0)
        except Exception:
            # Fall through to Django so DB/configuration errors are reported normally.
            pass

    # Only a full `migrate` (no positional app/target arguments) auto-repairs
    # legacy node_man migration history. Targeted commands such as
    # `migrate iam_migration` should be preceded by an explicit
    # `smooth_migrate_node_man` call in the deploy hook instead.
    is_full_migrate = (
        len(sys.argv) > 1
        and sys.argv[1] == "migrate"
        and all(arg.startswith("-") for arg in sys.argv[2:])
        and os.getenv("BK_NODEMAN_SKIP_SMOOTH_MIGRATE") != "1"
    )

    if is_full_migrate:
        import django

        django.setup()

        try:
            from apps.node_man.management.commands.smooth_migrate_node_man import Command

            Command().handle(
                dry_run=False,
                skip_backup=False,
                force_agent_config_fake=False,
            )
        except Exception as exc:
            print(f"Failed to smooth migrate node_man before migrate: {exc}", file=sys.stderr)
            raise

    execute_from_command_line(sys.argv)
