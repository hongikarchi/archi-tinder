"""Fake 'buildings' connection for the matching.py tests (no database)."""


class FakeBuildings:
    """Answers the snapshot query and tag-set queries from in-memory data.

    ids      publishable ids, already in tie-break order (the SQL ORDER BY)
    members  {bind parameter: ids} -- a selected expression is true for the ids
             listed under any of its parameters (lists match on their first item)

    Set `unpublished` to ids the publish re-check must reject. Re-checks are
    recorded in `checks`, the other queries in `calls`.
    """

    def __init__(self, ids=(), members=None):
        self.ids, self.members = list(ids), dict(members or {})
        self.calls, self.checks, self.fail, self._rows = [], [], False, []
        self.unpublished = set()

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close_all(self):
        self.closed = True

    def __getitem__(self, alias):
        assert alias == 'buildings'
        return self

    def execute(self, sql, params):
        if self.fail:
            raise RuntimeError('db down')
        if 'canonical_bld_id = ANY(%s) AND is_publishable = true' in sql:
            self.checks.append(list(params[0]))
            self._rows = [(b,) for b in reversed(params[0]) if b not in self.unpublished]
            return
        self.calls.append((sql, list(params)))
        if 'ORDER BY' in sql:
            self._rows = [(i,) for i in self.ids]
            return
        select = sql.split('SELECT canonical_bld_id, ')[2].split('FROM canonical_v2_buildings')[0]
        rest, columns = list(params), []
        for i in range(select.count(' AS t')):
            expr, select = select.split(f' AS t{i}', 1)
            own, rest = rest[:expr.count('%s')], rest[expr.count('%s'):]
            hit = set()
            for p in own:
                hit.update(self.members.get(p[0] if isinstance(p, list) else p, ()))
            columns.append(hit)
        everyone = self.ids + sorted(set().union(*columns) - set(self.ids))
        self._rows = [(b, *[b in c for c in columns]) for b in everyone
                      if any(b in c for c in columns)]

    def fetchall(self):
        return self._rows
