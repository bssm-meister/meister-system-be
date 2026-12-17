import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.mark.parametrize("existing", [False, True])
def test_upgrade_old_and_current_schema(monkeypatch, existing):
    spec = importlib.util.spec_from_file_location("year_migration", Path("alembic/versions/0002_years.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    conn = MagicMock()
    conn.execute.return_value.scalar.return_value = int(existing)
    monkeypatch.setattr(mod.context, "is_offline_mode", lambda: False)
    monkeypatch.setattr(mod.op, "get_bind", lambda: conn)
    execute = MagicMock()
    monkeypatch.setattr(mod.op, "execute", execute)
    mod.upgrade()
    sql = " ".join(str(c.args[0]) for c in execute.call_args_list)
    assert ("ADD COLUMN" in sql) is (not existing)
    assert ("ADD UNIQUE INDEX" in sql) is (not existing)
    assert "MODIFY COLUMN" in sql
