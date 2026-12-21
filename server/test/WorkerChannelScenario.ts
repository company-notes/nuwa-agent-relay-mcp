import { RemoteMCPScenario } from './BindingScenario';
import type { PollSocket } from '../src/WorkerPoll';
import { WorkerBridgeChannel, type ChannelState } from '../src/WorkerBridgeChannel';

/** Node has no Workers upgrade response. Keep the accepted socket alive across DO instances. */
class ScenarioSocket extends EventTarget implements PollSocket {
  readyState: number = WebSocket.OPEN;
  private accepted = false;
  private code?: number;

  constructor(private readonly onAccept: () => void) {
    super();
  }

  accept(): void {
    this.onAccept();
    this.accepted = true;

    if (this.code !== undefined) {
      this.close(this.code);
    }
  }

  close(code: number): void {
    this.readyState = WebSocket.CLOSED;
    this.code = code;

    if (this.accepted) {
      this.dispatchEvent(Object.assign(new Event('close'), { code }));
    }
  }
}

class ScenarioChannel extends WorkerBridgeChannel {
  constructor(private readonly runtime: ChannelState, private readonly onAccept: () => void) {
    super(runtime);
  }

  restart(): ScenarioChannel {
    return new ScenarioChannel(this.runtime, this.onAccept);
  }

  protected override openPoll(): Response {
    const socket = new ScenarioSocket(this.onAccept);
    this.runtime.acceptWebSocket(socket);

    return Object.assign(new Response(), { webSocket: socket });
  }
}

/** Reuse the production Worker channel with isolated test OAuth and durable storage. */
export class WorkerChannelScenario {
  readonly base = new RemoteMCPScenario();
  private idleChannel?: (id: unknown) => void;
  private beforeSubscription?: () => Promise<void>;
  private nextCall?: () => void;
  private readonly channels = new Map<unknown, ScenarioChannel>();

  constructor() {
    this.base.env.WORKER_BRIDGE = {
      idFromName: (name) => name,
      get: (id) => {
        if (!this.channels.has(id)) {
          const storage = new Map<string, unknown>();
          const transaction = {
            get: async <T>(key: string) => storage.get(key) as T | undefined,
            put: async <T>(key: string, value: T) => { storage.set(key, value); },
            delete: async (key: string) => storage.delete(key),
          };

          let accepted: PollSocket | undefined;
          const state: ChannelState = {
            storage: { ...transaction, transaction: (operation) => operation(transaction) },
            acceptWebSocket: (socket) => {
              accepted = socket;
            },
            getWebSockets: () => accepted ? [accepted] : [],
          };

          this.channels.set(id, new ScenarioChannel(state, () => this.idleChannel?.(id)));
        }

        return {
          fetch: (request: Request) => {
            const path = new URL(request.url).pathname;
            if (path === '/wait' && this.beforeSubscription) {
              const before = this.beforeSubscription;
              this.beforeSubscription = undefined;

              return before().then(() => this.channels.get(id)!.fetch(request));
            }

            const response = this.channels.get(id)!.fetch(request);
            if (path === '/call' && this.nextCall) {
              const notify = this.nextCall;
              this.nextCall = undefined;
              setImmediate(notify);
            }

            return response;
          },
        };
      },
    };
    this.base.install();
  }

  protected beforeNextSubscription(action: () => Promise<void>): void {
    this.beforeSubscription = action;
  }

  async hibernateWhenIdle(): Promise<void> {
    const id = await new Promise<unknown>((resolve) => {
      this.idleChannel = resolve;
    });
    this.idleChannel = undefined;

    const channel = this.channels.get(id)!;
    this.channels.set(id, channel.restart());
  }

  waitForNextCall(): Promise<void> {
    return new Promise((resolve) => {
      this.nextCall = resolve;
    });
  }

  close() {
    this.base.restore();
  }
}
