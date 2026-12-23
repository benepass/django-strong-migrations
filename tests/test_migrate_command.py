from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from strong_migrations.errors import UnsafeMigrationError
from strong_migrations.management.commands.migrate import Command


def _migration(app_label, name, operations=None):
    migration = MagicMock()
    migration.app_label = app_label
    migration.name = name
    migration.operations = operations or []
    return migration


def _options():
    return {
        "database": "default",
        "skip_checks": True,
        "skip_strong_migrations": False,
        "verbosity": 1,
        "interactive": False,
        "app_label": "legacyapp",
        "migration_name": "0004_rename_test_field_unsafe",
    }


class _Recorder:
    def __init__(self, applied_error_on=None):
        self.applied = []
        self.unapplied = []
        self.applied_error_on = applied_error_on

    def record_applied(self, app, name):
        if name == self.applied_error_on:
            raise RuntimeError(f"failed to record {name}")
        self.applied.append((app, name))

    def record_unapplied(self, app, name):
        self.unapplied.append((app, name))


def _run_handle(
    captured,
    *,
    check_error=None,
    state_error=False,
    applied_error_on=None,
    check_from="0002_rename_test_field",
):
    early = _migration("legacyapp", "0001_initial")
    checked_from = _migration("legacyapp", "0002_rename_test_field")
    operation = MagicMock()
    if state_error:
        operation.state_forwards.side_effect = RuntimeError("state forwards failed")
    unsafe = _migration(
        "legacyapp",
        "0004_rename_test_field_unsafe",
        operations=[operation],
    )
    recorder = _Recorder(applied_error_on=applied_error_on)
    real_migrate = MagicMock(return_value="migrated")
    captured["recorder"] = recorder
    captured["real_migrate"] = real_migrate

    executor = MagicMock()
    executor.loader.get_migration_by_prefix.return_value = unsafe
    executor.loader.get_migration.return_value = checked_from
    executor.recorder = recorder

    def migration_plan(targets=None):
        if targets and targets[0][1] == check_from:
            return [(early, False), (checked_from, False)]
        return [(unsafe, False)]

    executor.migration_plan.side_effect = migration_plan

    app_config = SimpleNamespace(
        check_safe_migrations_from=check_from,
        check_dms_safety=False,
    )
    connection = MagicMock()
    connection.settings_dict = {"ENGINE": "django.db.backends.sqlite3"}
    settings = SimpleNamespace(STRONG_MIGRATIONS_CHECK_DMS_REDSHIFT_SAFETY=False)

    def check_migration_safety(**kwargs):
        if check_error is not None:
            raise check_error

    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.connections",
                {"default": connection},
            )
        )
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.MigrationExecutor",
                return_value=executor,
            )
        )
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.apps.get_app_config",
                return_value=app_config,
            )
        )
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.settings",
                settings,
            )
        )
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.check_migration_safety",
                side_effect=check_migration_safety,
            )
        )
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.set_lock_timeout_from_settings"
            )
        )
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.reset_lock_timeout_from_settings"
            )
        )
        stack.enter_context(
            patch(
                "strong_migrations.management.commands.migrate.BaseMigrateCommand.handle",
                real_migrate,
            )
        )
        return Command().handle(**_options())


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(UnsafeMigrationError(), id="unsafe-migration"),
        pytest.param(RuntimeError("boom"), id="runtime-error"),
    ],
)
def test_unrecords_starting_plan_when_safety_check_raises(error):
    captured = {}

    with pytest.raises(type(error)):
        _run_handle(captured, check_error=error)

    expected = [
        ("legacyapp", "0001_initial"),
        ("legacyapp", "0002_rename_test_field"),
    ]
    assert captured["recorder"].applied == expected
    assert captured["recorder"].unapplied == expected
    captured["real_migrate"].assert_not_called()


def test_unrecords_starting_plan_when_state_forwards_raises():
    captured = {}

    with pytest.raises(RuntimeError, match="state forwards failed"):
        _run_handle(captured, state_error=True)

    expected = [
        ("legacyapp", "0001_initial"),
        ("legacyapp", "0002_rename_test_field"),
    ]
    assert captured["recorder"].applied == expected
    assert captured["recorder"].unapplied == expected
    captured["real_migrate"].assert_not_called()


def test_unrecords_starting_plan_when_recording_raises():
    captured = {}

    with pytest.raises(RuntimeError, match="failed to record 0002_rename_test_field"):
        _run_handle(captured, applied_error_on="0002_rename_test_field")

    assert captured["recorder"].applied == [("legacyapp", "0001_initial")]
    assert captured["recorder"].unapplied == [
        ("legacyapp", "0001_initial"),
        ("legacyapp", "0002_rename_test_field"),
    ]
    captured["real_migrate"].assert_not_called()


def test_exception_without_starting_plan_does_not_unrecord():
    captured = {}

    with pytest.raises(RuntimeError, match="boom"):
        _run_handle(captured, check_error=RuntimeError("boom"), check_from=None)

    assert captured["recorder"].applied == []
    assert captured["recorder"].unapplied == []
    captured["real_migrate"].assert_not_called()
