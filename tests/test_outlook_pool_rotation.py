import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import db


class OutlookPoolRotationTests(unittest.TestCase):
    @staticmethod
    def _storage_patches(root: Path) -> dict:
        return {
            '_ACCOUNTS_JSON': root / 'accounts.json', '_OUTLOOK_JSON': root / 'outlook.json',
            '_GENERIC_API_EMAIL_JSON': root / 'generic.json', '_DOMAIN_EMAIL_JSON': root / 'domain.json',
            '_JOBS_JSON': root / 'jobs.json', '_LEGACY_ACCOUNTS_JSON': root / 'legacy-accounts.json',
            '_LEGACY_OUTLOOK_JSON': root / 'legacy-outlook.json', '_LEGACY_JOBS_JSON': root / 'legacy-jobs.json',
            '_LEGACY_SQLITE': root / 'legacy.db', '_CODEX_DIR': root / 'codex',
            '_CODEX_AGENT_DIR': root / 'codex-agent', '_LEGACY_CODEX_EXPORT_STATE': root / 'state.json',
            '_SQLITE_READY': False, '_SQLITE_READY_PATH': None,
        }

    def test_released_failure_rotates_behind_untried_mailboxes(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(db, **self._storage_patches(Path(td))):
            records = [
                {'email': f'user{i}@example.test', 'password': 'pw', 'client_id': 'client', 'refresh_token': 'refresh'}
                for i in range(1, 4)
            ]
            self.assertEqual(db.import_outlook_accounts(records), (3, 0))
            with patch.object(db, '_now', side_effect=['2026-12-01T12:00:01', '2026-12-01T12:00:02',
                                                      '2026-12-01T12:00:03', '2026-12-01T12:00:04']):
                first = db.claim_next_outlook()
                db.release_outlook(first['email'], status='available', note='browser failed')
                second = db.claim_next_outlook()
                db.release_outlook(second['email'], status='available', note='browser failed')
                third = db.claim_next_outlook()
                db.release_outlook(third['email'], status='available', note='browser failed')
                self.assertEqual(db.get_outlook_by_email(first['email'])['note'], 'browser failed')
                recycled = db.claim_next_outlook()
            self.assertEqual([first['id'], second['id'], third['id']], [1, 2, 3])
            self.assertEqual(recycled['id'], 1)

    def test_failed_mailbox_is_not_claimed(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(db, **self._storage_patches(Path(td))):
            db.import_outlook_accounts([
                {'email': 'bad@example.test', 'password': 'pw', 'client_id': 'client', 'refresh_token': 'refresh'},
                {'email': 'good@example.test', 'password': 'pw', 'client_id': 'client', 'refresh_token': 'refresh'},
            ])
            first = db.claim_next_outlook()
            db.release_outlook(first['email'], status='failed')
            self.assertEqual(db.claim_next_outlook()['email'], 'good@example.test')


if __name__ == '__main__':
    unittest.main()
