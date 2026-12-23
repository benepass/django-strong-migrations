from threading import Thread

import os
import sqlite3


def test_migrate_command_with_safe_migrations(run_test_app_db, test_app_path):
    for result in run_test_app_db(command="python manage.py migrate testapp 0002"):
        assert result.returncode == 0
        assert "Applying testapp.0002_add_email... OK" in result.stdout


def test_migrate_command_with_unsafe_migrations_for_pg_with_sqllite(
    run_test_app_db, test_app_path
):
    for result in run_test_app_db(command="python manage.py migrate testapp 0003"):
        assert result.returncode == 0
        assert "Applying testapp.0003_index_email... OK" in result.stdout


def test_migrate_command_with_unsafe_migrations_for_pg_with_pg(
    run_test_app_db, test_app_path
):
    for result in run_test_app_db(
        command="python manage.py migrate testapp 0003", postgres=True
    ):
        assert result.returncode == 1

        assert "UNSAFE MIGRATION DETECTED" in result.stderr


def test_migrate_command_with_check_safe_migrations_from(run_test_app_db):
    # this app has check_safe_migrations_from = "0002_rename_test_field"
    # so this migration should succeed even though its unsafe
    for result in run_test_app_db(
        command="python manage.py migrate legacyapp 0002", appname="legacyapp"
    ):
        assert result.returncode == 0
        assert "Applying legacyapp.0002_rename_test_field... OK" in result.stdout


def _remove_sqlite_db(test_app_path):
    db_path = os.path.join(test_app_path, "db.sqlite3")
    for suffix in ("", "-wal", "-shm"):
        path = db_path + suffix
        if os.path.exists(path):
            os.remove(path)


def _legacyapp_migration_names(test_app_path):
    db_path = os.path.join(test_app_path, "db.sqlite3")
    with sqlite3.connect(db_path) as connection:
        return [
            name
            for (name,) in connection.execute(
                "select name from django_migrations where app = ? order by name",
                ("legacyapp",),
            )
        ]


def test_failed_safety_check_unrecords_temporary_starting_plan(
    run_test_app_db, test_app_path
):
    # legacyapp.check_safe_migrations_from is 0002. On a fresh database those
    # migrations are temporarily recorded as applied before the safety check.
    # 0004 is an unsafe rename, so the command must fail and leave no
    # legacyapp rows in django_migrations.
    try:
        for result in run_test_app_db(
            command="python manage.py migrate legacyapp 0004",
            appname="legacyapp",
            reset_after=False,
        ):
            assert result.returncode == 1
            assert "UNSAFE MIGRATION DETECTED" in result.stderr
            assert "0004_rename_test_field_unsafe" in result.stderr

        assert _legacyapp_migration_names(test_app_path) == []

        for result in run_test_app_db(
            command=(
                "python manage.py migrate legacyapp 0001 --skip-strong-migrations"
            ),
            appname="legacyapp",
            reset_before=False,
            reset_after=False,
        ):
            assert result.returncode == 0
            assert "Applying legacyapp.0001_initial... OK" in result.stdout
    finally:
        _remove_sqlite_db(test_app_path)


def test_migrate_command_with_safety_assured(run_test_app_db):
    # this migration has safety_assured = True, so should succeed
    for result in run_test_app_db(
        command="python manage.py migrate legacyapp 0003", appname="legacyapp"
    ):
        assert result.returncode == 0
        assert (
            "Applying legacyapp.0003_rename_test_field_marked_safe... OK"
            in result.stdout
        )


def run_test_migrate_command_with_skip_safety_checks(run_test_app_db):
    # this migration is unsafe and should fail
    for result in run_test_app_db(
        command="python manage.py migrate legacyapp 0004", appname="legacyapp"
    ):
        assert result.returncode == 1

        assert "UNSAFE MIGRATION DETECTED" in result.stderr

    # the unsafe migration should pass if we use --skip-safety-checks
    for result in run_test_app_db(
        command="python manage.py migrate legacyapp 0004 --skip-safety-checks",
        appname="legacyapp",
    ):
        assert result.returncode == 0
        assert "Applying testapp.0004_rename_test_field_unsafe... OK" in result.stdout


def _connect_postgres():
    kwargs = {
        "dbname": "test_project",
        "user": "postgres",
        "password": "postgres",
        "host": os.getenv("DB_HOST", "localhost"),
        "port": os.getenv("DB_PORT", "5432"),
    }
    try:
        import psycopg
    except ImportError:
        import psycopg2 as psycopg

    return psycopg.connect(**kwargs)


def hold_lock_on_legacymodel():
    # Pytest 9 collects check_safety before this module, and those tests configure
    # Django with the empty mock settings. A process-global connection then has no
    # database, so hold the lock on a direct connection instead.
    conn = _connect_postgres()
    try:
        conn.autocommit = False
        with conn.cursor() as cursor:
            cursor.execute("LOCK TABLE legacyapp_legacymodel IN ACCESS EXCLUSIVE MODE")
            cursor.execute("SELECT pg_sleep(2)")
        conn.commit()
    finally:
        conn.close()


def test_migrate_with_lock_timeout(run_test_app_db):
    if os.environ.get("DB") != "postgres":
        assert True

    for result in run_test_app_db(
        command="python manage.py migrate legacyapp 0001",
        appname="legacyapp",
        postgres=True,
        reset_after=False,
    ):
        assert result.returncode == 0

    Thread(target=hold_lock_on_legacymodel).start()

    for result in run_test_app_db(
        command="python manage.py migrate legacyapp 0003",
        appname="legacyapp",
        postgres=True,
        reset_before=False,
    ):
        assert result.returncode == 1

        assert "canceling statement due to lock timeout" in result.stderr
