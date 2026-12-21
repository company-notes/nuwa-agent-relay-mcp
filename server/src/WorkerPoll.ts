import type { WorkerBridgeNamespace } from './Env';

export interface PollSocket extends EventTarget {
  readonly readyState: number;
  close(code: number): void;
}

interface WorkerSocket extends PollSocket {
  accept(): void;
}

declare const WebSocketPair: new () => { 0: WorkerSocket; 1: PollSocket };

export interface PollState {
  acceptWebSocket(socket: PollSocket): void;
  getWebSockets(): PollSocket[];
}

/** Only a wake signal crosses the internal socket. Dispatch stays on the authenticated channel. */
export class WorkerPoll {
  static readonly header = 'x-worker-poll';
  private static readonly idle = 1000;
  static readonly ready = 4001;
  static readonly revoked = 4003;
  static readonly duration = 20_000;

  static open(state: PollState): Response {
    const pair = new WebSocketPair();
    state.acceptWebSocket(pair[1]);

    return new Response(null, { status: 101, webSocket: pair[0] } as ResponseInit);
  }

  private static wait(socket: WorkerSocket): Promise<number> {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        resolve(this.idle);
        socket.close(this.idle);
      }, this.duration);

      socket.addEventListener('close', (event) => {
        clearTimeout(timer);
        resolve((event as CloseEvent).code);
      });
      socket.addEventListener('error', () => {
        clearTimeout(timer);
        reject(new Error('Worker notification socket failed.'));
      });

      socket.accept();
    });
  }

  static async receive(channel: ReturnType<WorkerBridgeNamespace['get']>, ticket: string): Promise<Response> {
    const headers = { [this.header]: ticket };
    const response = await channel.fetch(new Request('https://worker-channel.internal/wait', {
      headers: { ...headers, Upgrade: 'websocket' },
    })) as Response & { webSocket?: WorkerSocket };

    if (!response.webSocket) {
      return response;
    }

    const code = await this.wait(response.webSocket);
    if (code === this.idle) {
      return Response.json({ request: null }, { headers: { 'cache-control': 'no-store' } });
    }
    if (code === this.revoked) {
      return Response.json({ error: 'Device authorization revoked.' }, { status: 403 });
    }

    if (code !== this.ready) {
      throw new Error('Worker notification socket disconnected.');
    }

    return channel.fetch(new Request('https://worker-channel.internal/claim', { method: 'POST', headers }));
  }
}
