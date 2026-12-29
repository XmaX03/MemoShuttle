"""Демонстрация SQLite для защиты MemoShuttle. Работает на временных данных."""
from pathlib import Path
import re
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / 'MemoShuttle-GitHub'
sys.path[:0] = [str(ROOT / 'outputs/MemoShuttle'), str(ROOT / 'work/win/app')]
from accounts import Accounts
from vault import Vault


def main():
    queries = re.findall(r'```sql\n(.*?)\n```', (HERE / '04-database.md').read_text(encoding='utf-8'), re.S)
    assert len(queries) == 5
    server = Accounts(':memory:')
    with tempfile.TemporaryDirectory() as path:
        vault = Vault(Path(path), 5)
        try:
            def request(action, **args):
                result = vault.execute(action, 'demo', args)
                if 'error' in result:
                    raise RuntimeError(result['error'])
                return result

            uid = request('begin', title='photo.jpg', size=1048576)['id']
            tail = dict(id=uid, pos=786432, raw=b'B' * 262144)
            for label in ('Сначала пришёл конец файла', 'Пришёл повтор той же части'):
                received = request('binary-write', **tail)['received']
                assert received == 262144 and not request('list')['files']
                print(label, '· принято', received, 'байт · файл пока скрыт')
            request('binary-write', id=uid, pos=0, raw=b'A' * 786432)
            assert len(request('list')['files']) == 1
            print('Пришло начало файла · файл готов')
            expected = [[('photo.jpg', 1048576, 1048576)], [(1048576, 1048576, 1)],
                        [(uid, 'photo.jpg', 1048576, 1048576, 6, 1048576)], [], [(0, 0)]]
            for i, sql in enumerate(queries):
                cursor = (server.db if i == 4 else vault.db).execute(sql)
                rows = cursor.fetchall()
                assert rows == expected[i], rows
                print('\nЗапрос', i + 1, '·', ' | '.join(col[0] for col in cursor.description))
                for row in rows:
                    print(*row, sep=' | ')
                if not rows:
                    print('Расхождений нет')
            pending = request('begin', title='pending.bin', size=3 * 1048576)['id']
            totals = vault.db.execute(queries[1]).fetchone()
            assert totals == (1048576, 4194304, 2)
            print('\nПосле резервирования ещё 3 МБ · занято 1 МБ · всего зарезервировано 4 МБ')
            request('cancel', id=pending)
        finally:
            vault.db.close()
            server.db.close()
    print('Проверка завершена. Временная база удалена.')


if __name__ == '__main__':
    main()
