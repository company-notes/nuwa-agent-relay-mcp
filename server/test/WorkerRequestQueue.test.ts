import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';

import { WorkerRequestQueue } from '../src/WorkerRequestQueue';

class QueueScenario {
  disconnects = 0;
  readonly queue = new WorkerRequestQueue(() => { this.disconnects += 1; });

  constructor(private readonly context: TestContext) {
    context.mock.timers.enable({ apis: ['setTimeout'] });
  }

  enqueue(requestID: string, name = 'work_status') {
    return this.queue.enqueue({ requestID, name, arguments: { jobId: requestID } });
  }

  dispatch(requestID: string, available: (name: string) => boolean = () => true) {
    const request = this.queue.dispatch(available);
    assert.equal(request?.requestID, requestID, 'Studio must receive the next authorized request.');
    assert.equal(this.queue.matches(requestID), true, 'Only the dispatched request may accept a result.');

    return request;
  }

  advance(milliseconds: number) {
    this.context.mock.timers.tick(milliseconds);
  }
}

test('a slow Studio accepts a bounded FIFO of callers without mixing results', async (context) => {
  const scenario = new QueueScenario(context);
  const first = scenario.enqueue('job-a');
  scenario.dispatch('job-a');

  const waiting = Array.from({ length: WorkerRequestQueue.maxWaiting }, (_, index) => {
    const id = 'job-' + index;
    return { id, result: scenario.enqueue(id) };
  });

  const overflow = await scenario.enqueue('overflow');
  assert.deepEqual(overflow, { error: 'Worker request queue is full; request was not dispatched.', status: 429 });

  scenario.queue.complete('first-result');
  assert.deepEqual(await first, { result: 'first-result' });

  for (const entry of waiting) {
    scenario.dispatch(entry.id);
    assert.equal(scenario.queue.matches('job-a'), false, 'A late first result cannot satisfy a later caller.');

    scenario.queue.complete(entry.id);
    assert.deepEqual(await entry.result, { result: entry.id });
  }

  assert.equal(scenario.queue.hasActive, false);
  assert.equal(scenario.disconnects, 0);
});

test('a caller whose queue deadline expires is never sent to Studio', async (context) => {
  const scenario = new QueueScenario(context);
  const first = scenario.enqueue('slow-job');
  scenario.dispatch('slow-job');
  const waiting = scenario.enqueue('expired-job');

  scenario.advance(WorkerRequestQueue.queueTimeout);
  assert.deepEqual(await waiting, {
    error: 'Worker request queue timed out; request was not dispatched.', status: 504,
  });

  assert.equal(scenario.queue.matches('slow-job'), true);

  scenario.queue.complete('completed');
  assert.deepEqual(await first, { result: 'completed' });
  assert.equal(scenario.queue.dispatch(() => true), null);
  assert.equal(scenario.disconnects, 0);
});

test('a lost execution result is not replayed and undispatched callers are released', async (context) => {
  const scenario = new QueueScenario(context);
  const dispatched = scenario.enqueue('start-job', 'work_start');
  scenario.dispatch('start-job');

  scenario.advance(20_000);
  const queued = scenario.enqueue('next-job', 'work_start');
  scenario.advance(WorkerRequestQueue.executionTimeout - 20_000);

  assert.deepEqual(await dispatched, {
    error: 'Worker response timed out; execution outcome is unknown. Check existing jobs and reuse the original requestId.',
    status: 504,
  });

  assert.deepEqual(await queued, {
    error: 'Studio disconnected; queued request was not dispatched.', status: 503,
  });

  assert.equal(scenario.disconnects, 1);
  assert.equal(scenario.queue.matches('start-job'), false);
  assert.equal(scenario.queue.dispatch(() => true), null);

  const recovered = scenario.enqueue('inspect-job');
  scenario.dispatch('inspect-job');
  scenario.queue.complete('recovered');
  assert.deepEqual(await recovered, { result: 'recovered' });
});

test('when Studio does not reconnect, waiting callers know nothing was dispatched', async (context) => {
  const scenario = new QueueScenario(context);
  const first = scenario.enqueue('first-job');
  const queued = scenario.enqueue('next-job');

  scenario.advance(WorkerRequestQueue.reconnectTimeout);
  assert.deepEqual(await first, { error: 'Studio did not reconnect; request was not dispatched.', status: 503 });
  assert.deepEqual(await queued, { error: 'Studio disconnected; queued request was not dispatched.', status: 503 });

  assert.equal(scenario.disconnects, 1);
  assert.equal(scenario.queue.hasActive, false);
});

test('revoking access distinguishes an in-flight dispatch from a queued dispatch', async (context) => {
  const scenario = new QueueScenario(context);
  const first = scenario.enqueue('first-job', 'work_start');
  scenario.dispatch('first-job');
  const next = scenario.enqueue('next-job', 'work_start');

  scenario.queue.revoke();
  assert.deepEqual(await first, { error: 'Device revoked; execution outcome is unknown.', status: 409 });
  assert.deepEqual(await next, { error: 'Device revoked before dispatch.', status: 409 });

  assert.equal(scenario.queue.dispatch(() => true), null);
  assert.equal(scenario.queue.matches('first-job'), false);
});

test('a changed capability denies a queued call but does not block the next authorized call', async (context) => {
  const scenario = new QueueScenario(context);
  const first = scenario.enqueue('first-job');
  scenario.dispatch('first-job');

  const removed = scenario.enqueue('removed-job', 'work_messages');
  const retained = scenario.enqueue('retained-job');
  scenario.queue.complete('completed');
  await first;

  scenario.dispatch('retained-job', (name) => name === 'work_status');
  assert.deepEqual(await removed, { error: 'Worker capability changed before dispatch.', status: 503 });

  scenario.queue.complete('retained');
  assert.deepEqual(await retained, { result: 'retained' });
});
