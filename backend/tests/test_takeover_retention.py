from datetime import datetime, timedelta, timezone
from scripts.backup_postgres_r2 import select_expired_backup_sets


def test_orphan_objects_do_not_displace_three_recoverable_backups():
    now = datetime.now(timezone.utc)
    objects = [{'key': f'orphan{i}.dump.enc', 'last_modified': now} for i in range(3)]
    for i in range(3):
        for suffix in ('.dump.enc', '.manifest.json'):
            objects.append({'key': f'complete{i}{suffix}', 'last_modified': now-timedelta(days=40+i)})
    assert select_expired_backup_sets(objects, now=now) == []
