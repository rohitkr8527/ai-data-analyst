import pytest

from app.exceptions import QueryRejected
from app.services.db import validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT COUNT(*) AS total FROM visits",
    "SELECT c.name FROM clinics c JOIN visits v ON c.id = v.clinic_id",
    "WITH totals AS (SELECT clinic_id, COUNT(*) AS n FROM visits GROUP BY clinic_id) SELECT n FROM totals",
    "SELECT clinic_id FROM visits UNION SELECT id FROM clinics",
    "SELECT COUNT(*) FROM visits ORDER BY COUNT(*) LIMIT 5",
])
def test_read_only_analytics(sql):
    assert "LIMIT" in validate_sql(sql, "analytics", {"clinics", "visits"})


@pytest.mark.parametrize("sql", [
    "DELETE FROM visits",
    "SELECT * FROM visits",
    "SELECT COUNT(*) FROM visits; SELECT id FROM clinics",
    "SELECT id FROM visits -- comment",
    "SELECT id FROM private_notes",
    "SELECT id FROM other_database.visits",
    "SELECT id FROM visits FOR UPDATE",
    "SELECT 1",
])
def test_rejects_outside_read_only_policy(sql):
    with pytest.raises(QueryRejected):
        validate_sql(sql, "analytics", {"clinics", "visits"})
