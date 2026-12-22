"""Exécuter les tests du bot dans des schémas PostgreSQL isolés (base de test)."""
import argparse
from contextlib import nullcontext
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from database import Postgres, connect


def test_connection(target):
    if str(target) != ':memory:':
        return connect(target)
    connection = Postgres(os.environ['TEST_POSTGRES_DSN'])
    schema = 'test_' + uuid.uuid4().hex
    connection.execute(f'CREATE SCHEMA {schema}')
    connection.execute(f'SET search_path TO {schema}')
    original_close = connection.close
    def close():
        connection.execute(f'DROP SCHEMA {schema} CASCADE')
        original_close()
    connection.close = close
    return connection


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--backend', choices=('sqlite', 'postgres'), default='postgres')
    parser.add_argument('--minimum', type=int, default=1)
    args = parser.parse_args()
    # Les migrations utilisent PostgreSQL même lorsque le catalogue utilise SQLite.
    backend = patch('catalogue.connect', side_effect=test_connection) if args.backend == 'postgres' else nullcontext()
    with backend:
        suite = unittest.defaultTestLoader.discover(str(Path(__file__).parent), pattern='test_*.py')
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun < args.minimum:
        raise SystemExit(f'Suite incomplète ({result.testsRun} tests sur {args.minimum} requis)')
    if result.skipped or result.expectedFailures:
        raise SystemExit('Tests ignorés ou échecs attendus détectés')
    raise SystemExit(not result.wasSuccessful())
