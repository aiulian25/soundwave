"""Keep the PostgreSQL release list in sync with the vendor guards SQLite skips."""
import ast
from pathlib import Path

from django.test import SimpleTestCase

from config.postgres_runner import REQUIRED


def requires_postgres(node):
    return any(
        isinstance(decorator, ast.Call)
        and ast.unparse(decorator.func) in {'skipUnless', 'unittest.skipUnless'}
        and decorator.args
        and ast.unparse(decorator.args[0]) == "connection.vendor == 'postgresql'"
        for decorator in node.decorator_list
    )


class PostgresGateTests(SimpleTestCase):
    def test_every_postgres_guard_has_a_release_entry(self):
        backend = Path(__file__).resolve().parents[2]
        guarded = set()
        for path in backend.rglob('test*.py'):
            module = '.'.join(path.relative_to(backend).with_suffix('').parts)
            for cls in ast.parse(path.read_bytes(), filename=str(path)).body:
                if not isinstance(cls, ast.ClassDef):
                    continue
                whole_class = requires_postgres(cls)
                for method in cls.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name.startswith('test_'):
                        if whole_class or requires_postgres(method):
                            guarded.add(f'{module}.{cls.name}.{method.name}')
        self.assertTrue(guarded)
        self.assertEqual(guarded.difference(REQUIRED), set(), 'Add missing IDs to config/postgres_tests.txt')
