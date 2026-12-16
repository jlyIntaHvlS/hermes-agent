"""The prepared-summary sidecar writes are best-effort through the worker store (defect ①,
t_887b74d1): their three durable write sites resolve to the worker's
``patch_session_model_config_best_effort`` verb, so an owner refusal cannot poison the store."""
from __future__ import annotations

from agent.context_compressor_durable import DurableStateMixin
from agent import prepared_compaction as pc


def _mixin(session_db):
    class Bound(DurableStateMixin):
        _session_id = 's'
        _persistence = None
        def __init__(self):
            self._session_db = session_db
    return Bound()


def test_best_effort_write_resolves_to_the_worker_store_verb_and_reports_refusal():
    writes = []
    class Store:
        def patch_session_model_config_best_effort(self, session_id, patch):
            writes.append((session_id, patch))
            return False
        def patch_session_model_config(self, session_id, patch):
            raise AssertionError('the critical verb must not be used for a best-effort write')
    bound = _mixin(Store())
    assert bound._durable_write('patch_session_model_config', 'prepared summary',
                                {'key': 1}, best_effort=True) is False
    assert writes == [('s', {'key': 1})]


def test_a_critical_write_still_uses_patch_session_model_config():
    writes = []
    class Store:
        def patch_session_model_config(self, session_id, patch):
            writes.append((session_id, patch))
        def patch_session_model_config_best_effort(self, *a, **k):
            raise AssertionError('critical writes must not take the best-effort verb')
    bound = _mixin(Store())
    assert bound._durable_write('patch_session_model_config', 'prepared summary', {'key': 1}) is True
    assert writes == [('s', {'key': 1})]


def test_best_effort_write_falls_back_to_the_critical_verb_on_a_duck_store():
    """A session_db with no writer handle and no best-effort verb keeps the critical verb, so the
    write is not silently dropped (review S2, t_887b74d1)."""
    writes = []
    class DuckStore:
        def patch_session_model_config(self, session_id, patch):
            writes.append((session_id, patch))
    bound = _mixin(DuckStore())
    assert bound._durable_write('patch_session_model_config', 'prepared summary',
                                {'key': 2}, best_effort=True) is True
    assert writes == [('s', {'key': 2})]


def test_best_effort_write_keeps_gateway_noop_semantics_without_a_warning(caplog):
    """GatewaySessionStore synthesizes a refusing callable for any unknown verb via __getattr__;
    it owns patch_session_model_config as a noop (None -> True). A best-effort write must stay on
    that verb: no refusal, no INFO persist-failed log (review S2, t_887b74d1)."""
    import logging
    class GatewayLike:
        def __getattr__(self, name):
            if name == 'patch_session_model_config':
                return lambda *a, **k: None  # the gateway owns the write (_noop)
            def refused(*a, **k):
                raise ValueError(f'{name} is not on the gateway session yet; nothing was written')
            return refused
    bound = _mixin(GatewayLike())
    with caplog.at_level(logging.INFO, logger='agent.context_compressor'):
        assert bound._durable_write('patch_session_model_config', 'prepared summary',
                                    {'key': 3}, best_effort=True) is True
    assert not [r for r in caplog.records if 'persist failed' in r.getMessage()]


class _Compressor:
    _session_id = 's'
    def __init__(self, row=None):
        self.row = row
        self.writes = []
    def _durable_write(self, method, label, *args, **kwargs):
        self.writes.append((method, label, args, kwargs))
        return False
    def _durable_read(self, *args, **kwargs):
        return (True, self.row) if self.row is not None else (False, None)


def _entry():
    return pc.PreparedSummary('s', 0, 2, (), 'PREPARED summary', 'body', telemetry={})


def test_prepared_summary_save_forget_restore_are_all_best_effort():
    entry = _entry()
    row = pc._saved_row(entry)

    save = _Compressor()
    state = pc.PreparedCompaction()
    state._entry = entry
    state.save(save, 'chat closed', 'chat_closed')
    assert save.writes == [('patch_session_model_config', 'prepared summary',
                            ({pc.SAVED_SUMMARY_KEY: row},), {'best_effort': True})]

    forget = _Compressor()
    pc.PreparedCompaction().forget(forget)
    assert forget.writes == [('patch_session_model_config', 'prepared summary',
                              ({pc.SAVED_SUMMARY_KEY: None},), {'best_effort': True})]

    restore = _Compressor(row=row)
    pc.PreparedCompaction().restore(restore)
    assert restore.writes == [('patch_session_model_config', 'prepared summary',
                               ({pc.SAVED_SUMMARY_KEY: None},), {'best_effort': True})]
