import assert from 'node:assert/strict';
import test, { type TestContext } from 'node:test';

import { MESSAGE_ID, RemoteMCPScenario, RUNTIME_SECRET, SESSION_A, THREAD_ID } from './BindingScenario';
import { WorkerChannelScenario } from './WorkerChannelScenario';
import provider from '../../worker-provider.json';

class WorkerDeviceScenario extends WorkerChannelScenario {
  private readonly jobs = new Map<string, string[]>();
  private route = '';
  static readonly assistantIdentity = { type: 'bot', platform: 'rakazo', botId: 'test-bot' };
  private readonly routedStarts: unknown[] = [];
  private readonly tools = ['fleet_status', 'work_list', 'work_start', 'work_status', 'work_messages', 'work_continue',
    'worker_notification_status'].map((name) => {
    const identityRequired = provider.identityTools.includes(name);
    const properties = name === 'worker_notification_status'
      ? { assistantIdentity: provider.assistantIdentitySchema }
      : { jobId: { type: 'string' }, task: { type: 'string' },
        message: { type: 'string' }, requestId: { type: 'string' },
        ...(identityRequired ? { assistantIdentity: provider.assistantIdentitySchema } : {}) };

    return { name, description: 'Local ' + name,
      inputSchema: { type: 'object', properties, ...(identityRequired ? { required: ['assistantIdentity'] } : {}) } };
  });

  static async paired(context: TestContext): Promise<WorkerDeviceScenario> {
    const scenario = new WorkerDeviceScenario();
    context.after(() => scenario.close());

    await scenario.pair();

    return scenario;
  }

  private studio(operation: string, body: Record<string, unknown> = {}, token = 'oauth-b') {
    return this.base.application.handle(new Request('https://mcp.agent-relay.company-notes.com/worker-bridge/' + operation, {
      method: 'POST', headers: { authorization: 'Bearer ' + token, 'content-type': 'application/json' },
      body: JSON.stringify({ route: this.route, ...body }),
    }));
  }

  async pair() {
    const response = await this.base.tool('worker_provider_pair', {});

    assert.equal(response.result.isError, undefined);
    const { pairingCode, authorizationURL, expiresInSeconds } = JSON.parse(response.result.content[0].text);
    assert.equal(expiresInSeconds, 300);
    assert.equal(authorizationURL, 'https://mcp.agent-relay.company-notes.com/worker-pairing');

    const landing = await this.base.application.handle(new Request(authorizationURL));
    assert.equal(landing.status, 200);
    const html = await landing.text();
    assert.match(html, /<title>Nuwa Studio — Connect Worker Workbench<\/title>/);
    assert.match(html, /<h1>Connect your Worker Workbench<\/h1>/);
    assert.match(html, /href="nuwa-studio-worker:pair"/);
    assert.ok(!html.includes(pairingCode), 'The public entrypoint must never contain the pairing secret.');
    assert.doesNotMatch(html, /<script|http-equiv="refresh"|<form/i,
      'The owner must initiate Studio explicitly; the public page never submits credentials.');

    const [route, secret] = pairingCode.split('.');
    this.route = route;

    assert.equal((await this.studio('pair', { secret: 'wrong' })).status, 403);
    assert.equal((await this.studio('pair', { secret })).status, 200);
    assert.equal((await this.studio('pair', { secret }, 'oauth-c')).status, 403);

    const ownStatus = await this.base.tool('worker_provider_status', {});
    const own = JSON.parse(ownStatus.result.content[0].text);
    const otherStatus = await this.base.tool('worker_provider_status', {}, 'oauth-c');
    const other = JSON.parse(otherStatus.result.content[0].text);

    assert.equal(own.connectionID, route);
    assert.equal(own.paired, true);

    assert.match(other.connectionID, /^[a-f0-9]{64}$/);
    assert.notEqual(other.connectionID, own.connectionID);
    assert.equal(other.paired, false);
    assert.ok(!ownStatus.result.content[0].text.includes(secret), 'A connection ID is not the pairing secret.');
  }

  private async waitForOnline() {
    for (let attempt = 0; attempt < 50; attempt += 1) {
      const status = await this.base.tool('worker_provider_status', {});
      if (JSON.parse(status.result.content[0].text).online) {
        return;
      }

      await new Promise<void>((resolve) => setTimeout(resolve, 10));
    }

    assert.fail('Studio did not become online.');
  }

  private async respond(poll: Promise<Response>) {
    const response = await poll;
    assert.equal(response.status, 200);
    const { request } = await response.json() as {
      request: { requestID: string; name: string; arguments: Record<string, string> };
    };
    const { name, arguments: args } = request;
    let data: unknown;

    switch (name) {
      case 'worker_notification_status':
        assert.deepEqual(args.assistantIdentity, WorkerDeviceScenario.assistantIdentity);
        data = { registered: true, enabled: true, managedByStudio: true };
        break;
      case 'work_start':
        this.jobs.set('job-a', [args.task]);
        this.routedStarts.push(args.assistantIdentity);
        data = { job: { jobId: 'job-a' }, created: true, notificationBound: true };
        break;
      case 'work_continue':
        assert.deepEqual(args.assistantIdentity, WorkerDeviceScenario.assistantIdentity);
        this.jobs.get(args.jobId)!.push(args.message);
        data = { job: { jobId: args.jobId }, replayed: false };
        break;
      case 'work_status':
        data = { jobId: args.jobId, messages: this.jobs.get(args.jobId) };
        break;
      case 'work_messages':
        data = { messages: this.jobs.get(args.jobId) };
        break;
      case 'work_list':
        data = { jobs: [...this.jobs.keys()] };
        break;
      default:
        data = { reachable: true };
    }

    const result = { content: [{ type: 'text', text: JSON.stringify(data) }], structuredContent: data };
    assert.equal((await this.studio('result', { requestID: request.requestID, result }, 'oauth-c')).status, 403);
    assert.equal((await this.studio('result', { requestID: request.requestID, result })).status, 200);
    assert.equal((await this.studio('result', { requestID: request.requestID, result })).status, 409);
  }

  async call(name: string, args: Record<string, unknown>, checkCatalog = false) {
    const poll = this.studio('poll', { tools: this.tools });
    await this.waitForOnline();

    if (checkCatalog) {
      const list = await this.base.toolSchemas();
      const names = list.result.tools.map((tool: { name: string }) => tool.name);
      assert.ok(names.includes('sendToAgent'));
      assert.ok(names.includes('work_start'));
      assert.ok(!names.includes('arbitrary_shell'));

      for (const item of list.result.tools.filter((tool: { name: string }) => /^(worker_|work_|fleet_)/.test(tool.name))) {
        assert.match(item.description, /Worker Workbench/, item.name);
      }

      assert.match(list.result.tools.find((item: { name: string }) => item.name === 'work_start').description, /Local work_start/);

      const start = list.result.tools.find((tool: { name: string }) => tool.name === 'work_start');
      assert.deepEqual(start.inputSchema, this.tools.find((tool) => tool.name === 'work_start')!.inputSchema);
      const other = await this.base.tool('work_start', args, 'oauth-c');
      assert.equal(other.result.isError, true);
    }

    const [call] = await Promise.all([this.base.tool(name, args), this.respond(poll)]);
    assert.equal(call.result.isError, undefined);

    return JSON.parse(call.result.content[0].text);
  }

  async callBetweenPolls(name: string, args: Record<string, unknown>) {
    const call = this.base.tool(name, args);
    await new Promise<void>((resolve) => setTimeout(resolve, 30));

    const poll = this.studio('poll', { tools: this.tools });
    const [response] = await Promise.all([call, this.respond(poll)]);
    assert.equal(response.result.isError, undefined);

    return JSON.parse(response.result.content[0].text);
  }

  async verifyParallelReads(jobID: string, expected: string[]) {
    const poll = this.studio('poll', { tools: this.tools });
    await this.waitForOnline();

    const status = this.base.tool('work_status', { jobId: jobID });
    const first = await poll;
    const arrived = this.waitForNextCall();
    const messages = this.base.tool('work_messages', { jobId: jobID });
    await arrived;

    await this.respond(Promise.resolve(first));
    const statusResult = await status;
    assert.equal(statusResult.result.isError, undefined);
    assert.deepEqual(JSON.parse(statusResult.result.content[0].text), { jobId: jobID, messages: expected });

    const nextPoll = this.studio('poll', { tools: this.tools });
    try {
      const [result] = await Promise.all([
        messages.then((response) => {
          assert.equal(response.result.isError, undefined, response.result.content[0].text);
          return JSON.parse(response.result.content[0].text);
        }),
        this.respond(nextPoll),
      ]);

      assert.deepEqual(result, { messages: expected });
    } finally {
      await this.studio('revoke');
      await nextPoll;
    }
  }

  async verifyNotificationFlow() {
    const identity = { assistantIdentity: WorkerDeviceScenario.assistantIdentity };
    const status = await this.call('worker_notification_status', identity);
    assert.deepEqual(status, { registered: true, enabled: true, managedByStudio: true });

    for (const [name, args] of [
      ['worker_notification_status', {}],
      ['worker_notification_status', { ...identity, secret: 'not accepted through MCP' }],
      ['work_start', { task: 'Missing identity' }],
      ['work_start', { task: 'Invalid identity', assistantIdentity: { type: 'bot', botId: 'test-bot' } }],
      ['work_start', { task: 'Private route', ...identity, notificationRouteId: 'c'.repeat(64) }],
      ['work_continue', { jobId: 'job-a', ...identity, notificationSetupToken: 'c'.repeat(64) }],
    ] as const) {
      const denied = await this.base.tool(name, args);
      assert.equal(denied.result.isError, true, name);
    }

    const other = await this.base.tool('worker_notification_status', identity, 'oauth-c');
    assert.equal(other.result.isError, true, 'Another OAuth grant must not access the paired Worker.');

    const started = await this.call('work_start', {
      requestId: 'travel-start', task: 'Build a travel planner.', ...identity,
    });
    assert.deepEqual(this.routedStarts, [identity.assistantIdentity]);
    assert.equal(started.notificationBound, true);

    const jobID = started.job.jobId;
    await this.call('work_continue', {
      requestId: 'travel-continue', jobId: jobID, message: 'Add expense splitting.', ...identity,
    });
    assert.deepEqual((await this.call('work_status', { jobId: jobID })).messages,
      ['Build a travel planner.', 'Add expense splitting.']);
  }

  async verifySubscriptionRace() {
    let call: ReturnType<RemoteMCPScenario['tool']> | undefined;
    this.beforeNextSubscription(() => {
      const arrived = this.waitForNextCall();
      call = this.base.tool('work_list', {});

      return arrived;
    });

    await this.respond(this.studio('poll', { tools: this.tools }));

    assert.ok(call, 'The assistant must have called before the subscription opened.');
    assert.equal((await call).result.isError, undefined, 'Work during subscription must not wait for another poll.');
  }

  async verifyIdleTimeout(context: TestContext) {
    context.mock.timers.enable({ apis: ['setTimeout'] });

    const idle = this.hibernateWhenIdle();
    const poll = this.studio('poll', { tools: this.tools });
    await idle;

    context.mock.timers.tick(20_000);
    assert.deepEqual(await (await poll).json(), { request: null }, 'An idle Studio must be free to poll again.');
    context.mock.timers.reset();

    assert.deepEqual(await this.call('work_list', {}), { jobs: [] });
  }

  async verifyIdleDelivery() {
    const idle = this.hibernateWhenIdle();
    const poll = this.studio('poll', { tools: this.tools });

    try {
      await idle;
      assert.equal((await this.studio('poll', { tools: [] })).status, 409,
        'Another poll must not replace the sleeping Studio.');

      const [call] = await Promise.all([this.base.tool('work_list', {}), this.respond(poll)]);
      assert.deepEqual(JSON.parse(call.result.content[0].text), { jobs: [] },
        'The first call after hibernation must reach the original Studio.');
    } finally {
      await this.studio('revoke');
      await poll;
    }
  }

  async verifyRevocation() {
    const poll = this.studio('poll', { tools: this.tools });
    await this.waitForOnline();
    assert.equal((await this.studio('revoke')).status, 200);
    assert.equal((await poll).status, 403);
    const denied = await this.base.tool('work_start', { task: 'Must not run.' });
    assert.equal(denied.result.isError, true);
    const list = await this.base.toolSchemas();
    assert.ok(!list.result.tools.some((tool: { name: string }) => tool.name === 'work_start'));
    assert.ok(list.result.tools.some((tool: { name: string }) => tool.name === 'sendToAgent'));
  }
}

test('a paired remote assistant discovers, starts and continues a local job', async () => {
  const scenario = new WorkerDeviceScenario();

  try {
    await scenario.pair();

    assert.deepEqual(await scenario.call('work_list', {}, true), { jobs: [] });
    const started = await scenario.callBetweenPolls('work_start', { requestId: 'marketing-start', task: 'Build a marketing tracker.',
      assistantIdentity: WorkerDeviceScenario.assistantIdentity });
    const jobID = started.job.jobId;
    await scenario.call('work_continue', { requestId: 'marketing-continue', jobId: jobID, message: 'Add monthly ROAS.',
      assistantIdentity: WorkerDeviceScenario.assistantIdentity });
    const status = await scenario.call('work_status', { jobId: jobID });

    assert.deepEqual(status.messages, ['Build a marketing tracker.', 'Add monthly ROAS.']);
    assert.deepEqual(await scenario.call('work_list', {}), { jobs: [jobID] });
    await scenario.verifyRevocation();
  } finally {
    scenario.close();
  }
});

test('a paired Studio receives work queued during subscription', async (context) => {
  const scenario = await WorkerDeviceScenario.paired(context);

  await scenario.verifySubscriptionRace();
});

test('Studio renews an empty poll after hibernation', { timeout: 5000 }, async (context) => {
  const scenario = await WorkerDeviceScenario.paired(context);

  await scenario.verifyIdleTimeout(context);
});

test('an idle Studio releases the DO and receives work after hibernation', { timeout: 5000 }, async (context) => {
  const scenario = await WorkerDeviceScenario.paired(context);

  await scenario.verifyIdleDelivery();
});

test('a paired assistant can read status and messages of a job in parallel', async () => {
  const scenario = new WorkerDeviceScenario();

  try {
    await scenario.pair();
    const task = 'Build a daily walking tracker.';
    const started = await scenario.call('work_start', {
      requestId: 'walking-start', task, assistantIdentity: WorkerDeviceScenario.assistantIdentity,
    });

    await scenario.verifyParallelReads(started.job.jobId, [task]);
  } finally {
    scenario.close();
  }
});

test('a paired assistant configures notification routing and starts and continues work', async () => {
  const scenario = new WorkerDeviceScenario();

  try {
    await scenario.pair();
    await scenario.verifyNotificationFlow();
  } finally {
    scenario.close();
  }
});

test('existing messaging and tool discovery remain available during a Worker channel outage', async () => {
  const scenario = new RemoteMCPScenario();
  let channelLookups = 0;
  scenario.env.WORKER_BRIDGE = {
    idFromName: (name) => name,
    get: () => {
      channelLookups += 1;
      throw new Error('Simulated Worker channel outage.');
    },
  };
  scenario.install();

  try {
    const bound = await scenario.bind();
    assert.equal(bound.status, 201);

    const catalog = await scenario.toolSchemas();
    const names = catalog.result.tools.map((tool: { name: string }) => tool.name);
    assert.ok(names.includes('sendToAgent'));
    assert.ok(names.includes('relayReplyThread'));
    assert.ok(!names.includes('work_start'));
    assert.equal(channelLookups, 1);

    const sent = await scenario.tool('sendToAgent', {
      to: 'nuwa/author/main', message: 'Please review the change.',
    });
    const reply = await scenario.tool('relayReplyThread', {
      threadID: THREAD_ID, messageID: MESSAGE_ID, body: 'Same Thread reply.',
    });

    assert.equal(sent.result.isError, undefined);
    assert.equal(reply.result.isError, undefined);
    assert.equal(channelLookups, 1, 'Messaging must not depend on the Worker channel.');

    assert.equal(scenario.calls.length, 2);
    for (const call of scenario.calls) {
      assert.equal(call.url.searchParams.get('session_id'), SESSION_A);
      assert.equal(call.headers.get('x-nuwa-runtime-token'), RUNTIME_SECRET);
    }

    const { submissionID, ...body } = scenario.calls[1].body as Record<string, unknown>;
    assert.match(String(submissionID), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    assert.deepEqual(body, { body: 'Same Thread reply.', messageID: MESSAGE_ID });
    assert.equal(scenario.database.rows.size, 1);
    assert.equal(scenario.resumeCount, 1);
  } finally {
    scenario.restore();
  }
});

test('a new assistant on a paired offline Worker receives a complete owner handoff procedure', async () => {
  const scenario = new WorkerDeviceScenario();

  try {
    await scenario.pair();
    const response = await scenario.base.tool('worker_provider_status', {});
    const status = JSON.parse(response.result.content[0].text);

    assert.equal(status.paired, true);
    assert.equal(status.online, false);
    assert.deepEqual(status.tools, []);
    assert.equal(status.authorizationURL, 'https://mcp.agent-relay.company-notes.com/worker-pairing');
    assert.match(status.authorizationInstructions, /Never use Computer Use/);
    assert.match(status.authorizationInstructions, /連接個人工作台/);
    assert.match(status.authorizationInstructions, /工作台完成通知/);
    assert.match(status.authorizationInstructions, /Rakazo.*schedule_list.*schedule_create/);
    assert.match(status.authorizationInstructions, /type, platform, botId/);
    assert.match(status.authorizationInstructions, /Webhook URL.*key.*chat/i);
    assert.match(status.authorizationInstructions, /do not request another pairing code/i);

    const list = await scenario.base.toolSchemas();
    const tool = list.result.tools.find((item: { name: string }) => item.name === 'worker_provider_status');
    assert.match(tool.description, /^Never use Computer Use/);
  } finally {
    scenario.close();
  }
});
