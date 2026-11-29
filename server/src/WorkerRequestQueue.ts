import type { WorkerRequest } from './WorkerBridgeProtocol';

type Failure = { error: string; status: number };
type Outcome = { result: unknown } | Failure;
type PendingCall = {
  request: WorkerRequest;
  finish: (outcome: Outcome) => void;
  timer?: ReturnType<typeof setTimeout>;
};
type ActiveCall = { entry: PendingCall; dispatched: boolean };

/** Owns FIFO admission, correlation and deadlines for one serial Studio channel. */
export class WorkerRequestQueue {
  static readonly maxWaiting = 8;
  static readonly queueTimeout = 30_000;
  static readonly reconnectTimeout = 5_000;
  static readonly executionTimeout = 45_000;

  private readonly pending: PendingCall[] = [];
  private active?: ActiveCall;

  constructor(private readonly onDisconnect: () => void) {}

  private static settle(entry: PendingCall, outcome: Outcome): void {
    clearTimeout(entry.timer);
    entry.finish(outcome);
  }

  get hasActive(): boolean {
    return this.active !== undefined;
  }

  get isExecuting(): boolean {
    return this.active?.dispatched === true;
  }

  matches(requestID: unknown): boolean {
    return this.active?.dispatched === true && this.active.entry.request.requestID === requestID;
  }

  private cancelAll(activeOutcome: Failure, pendingOutcome: Failure): void {
    const active = this.active;
    this.active = undefined;

    if (active) {
      WorkerRequestQueue.settle(active.entry, activeOutcome);
    }

    for (const entry of this.pending.splice(0)) {
      WorkerRequestQueue.settle(entry, pendingOutcome);
    }
  }

  private disconnect(activeOutcome: Failure): void {
    this.onDisconnect();
    this.cancelAll(activeOutcome, { error: 'Studio disconnected; queued request was not dispatched.', status: 503 });
  }

  private activate(entry: PendingCall): void {
    clearTimeout(entry.timer);
    this.active = { entry, dispatched: false };

    entry.timer = setTimeout(() => {
      this.disconnect({ error: 'Studio did not reconnect; request was not dispatched.', status: 503 });
    }, WorkerRequestQueue.reconnectTimeout);
  }

  private expire(entry: PendingCall): void {
    const index = this.pending.indexOf(entry);
    this.pending.splice(index, 1);
    WorkerRequestQueue.settle(entry, { error: 'Worker request queue timed out; request was not dispatched.', status: 504 });
  }

  enqueue(request: WorkerRequest): Promise<Outcome> {
    if (this.pending.length >= WorkerRequestQueue.maxWaiting) {
      return Promise.resolve({ error: 'Worker request queue is full; request was not dispatched.', status: 429 });
    }

    return new Promise((finish) => {
      const entry: PendingCall = { request, finish };

      if (!this.active) {
        this.activate(entry);
        return;
      }

      this.pending.push(entry);
      entry.timer = setTimeout(() => this.expire(entry), WorkerRequestQueue.queueTimeout);
    });
  }

  private finish(outcome: Outcome): void {
    const active = this.active;

    if (!active) {
      return;
    }

    this.active = undefined;
    WorkerRequestQueue.settle(active.entry, outcome);

    const next = this.pending.shift();
    if (next) {
      this.activate(next);
    }
  }

  dispatch(available: (name: string) => boolean): WorkerRequest | null {
    while (this.active) {
      const active = this.active;
      const { entry } = active;

      if (!available(entry.request.name)) {
        this.finish({ error: 'Worker capability changed before dispatch.', status: 503 });
        continue;
      }

      active.dispatched = true;
      clearTimeout(entry.timer);
      entry.timer = setTimeout(() => {
        this.disconnect({
          error: 'Worker response timed out; execution outcome is unknown. Check existing jobs and reuse the original requestId.',
          status: 504,
        });
      }, WorkerRequestQueue.executionTimeout);

      return entry.request;
    }

    return null;
  }

  complete(result: unknown): void {
    this.finish({ result });
  }

  revoke(): void {
    const activeError = this.isExecuting
      ? 'Device revoked; execution outcome is unknown.'
      : 'Device revoked before dispatch.';

    this.cancelAll({ error: activeError, status: 409 },
      { error: 'Device revoked before dispatch.', status: 409 });
  }
}
