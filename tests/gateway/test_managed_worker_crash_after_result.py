"""A managed worker that already delivered its accepted final result and then failed still
converges on that answer instead of publishing 'Worker execution is unknown' (defect ②,
t_887b74d1). Real child process, real SQLite authority; the owner accepts the result frame,
sends finish, and then sees the worker die or report an error."""
import asyncio
import subprocess
import sys
from types import SimpleNamespace

import pytest

from gateway.session_contract import SessionActor, SessionRef

CHILD = """import json, os, sys, psutil
from hermes_cli.process_identity import worker_birth
me = psutil.Process()
out = os.fdopen(os.dup(sys.stdout.fileno()), 'wb', buffering=0)
def send(frame):
    out.write((json.dumps(frame) + '\\n').encode())
send({'type': 'hello', 'pid': me.pid, 'birth': worker_birth(me), 'ancestors': [p.pid for p in me.parents()[:3]]})
for line in sys.stdin.buffer:
    frame = json.loads(line)
    if 'version' in frame:
        send({'type': 'result', 'result': {'final_response': 'ACCEPTED_ANSWER', 'model': 'm'}})
        send({'type': 'error', 'reason': 'managed_worker_failed'})
        import time
        time.sleep(60)  # stay alive for close() to reap: the loss is the error frame, not teardown
"""


@pytest.mark.platforms("linux")
def test_worker_loss_after_accepted_result_keeps_the_answer(tmp_path, monkeypatch):
    from gateway import session_managed_worker as managed
    from gateway.session_authority import LiveSession, SessionAuthority, admission_row
    from gateway.session_contract import Submission
    from gateway.session_policy import build_policy
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session

    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    db = open_persistence(profile_scope(home=tmp_path))
    seed_session(db, 's', 'test')
    runner = SimpleNamespace(_draining=False, _cached_agent_for=lambda route: None,
                             _adapter_for_source=lambda source: None)
    authority = SessionAuthority(runner, profile_id='owned', instance_id='i',
                                 epoch=db.runtime.begin_epoch(instance_id='i'),
                                 persistence=open_persistence(profile_scope(home=tmp_path)))
    authority.sessions['s'] = LiveSession(SimpleNamespace(platform=None, user_id='human', chat_id='c'), 'route')
    actor = SessionActor('human', 'owned', frozenset({'session:submit', 'session:control'}), 'cli')
    ref = SessionRef('owned', 's')
    monkeypatch.setattr(authority, '_schedule', lambda ref: None)
    spawned = []

    class Child(subprocess.Popen):
        def __init__(self, args, **kw):
            super().__init__([sys.executable, '-c', CHILD], **kw)
            spawned.append(self)
    monkeypatch.setattr(managed.subprocess, 'Popen', Child)
    policy = build_policy({'cwd': str(tmp_path), 'model': 'm'}, {}, profile_terminal=False)

    async def scenario():
        await authority.submit(actor, Submission('turn', ref, {'text': 'go'}, 'queue'))
        row = admission_row(db.admissions.claim(epoch=authority.epoch, session_id='s'))
        authority._stamp_claim(ref, authority.sessions['s'], row)  # the drain's claim stamp
        async with asyncio.timeout(40):
            return row, await managed.execute_managed(authority, ref, row, policy)
    with db, authority.persistence:
        row, response = asyncio.run(scenario())
        status = db.admissions.get(admission_id=row['admission_id']).status
    assert response == 'ACCEPTED_ANSWER'
    captured = authority.pending_results[row['admission_id']]
    assert captured['result']['final_response'] == 'ACCEPTED_ANSWER'
    assert status == 'started', 'the accepted turn was marked unknown instead of reaching settlement'
    assert spawned[0].poll() is not None, "close() did not reap the worker"
