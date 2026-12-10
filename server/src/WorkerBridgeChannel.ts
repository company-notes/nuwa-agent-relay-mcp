import { Logger } from './Logger';
import { WorkerBridgeProtocol as Protocol, type WorkerPrincipal, type WorkerRequest, type WorkerTool } from './WorkerBridgeProtocol';
import { WorkerRequestQueue } from './WorkerRequestQueue';
import { WorkerAttachmentUploads, type AttachmentTransaction } from './WorkerAttachmentUploads';

type PendingPair = { organizationID: string; remoteGrant: string; digest: string; expiresAt: number };
type PairedDevice = { organizationID: string; remoteGrant: string; studioGrant: string; pairID?: string };
type PairState = PendingPair | PairedDevice;

interface ChannelStorage extends AttachmentTransaction {
  transaction<T>(operation: (storage: AttachmentTransaction) => Promise<T>): Promise<T>;
}

type WaitingStudio = { finish: (response: Response) => void; timer: ReturnType<typeof setTimeout> };

/** One isolated OAuth grant's device binding and live, non-replayed request channel. */
export class WorkerBridgeChannel {
  private static readonly logger = Logger.forModule('worker.bridge');
  private catalog: WorkerTool[] = [];
  private lastSeen = 0;
  private waiting?: WaitingStudio;
  private readonly requests = new WorkerRequestQueue(() => this.markOffline());

  constructor(private readonly state: { storage: ChannelStorage }) {}

  private static response(data: unknown, status = 200): Response {
    return Response.json(data, { status, headers: { 'cache-control': 'no-store' } });
  }

  private static failure(message: string, status: number): Response {
    return this.response({ error: message }, status);
  }

  private static paired(binding: PairState | undefined): binding is PairedDevice {
    return binding !== undefined && 'studioGrant' in binding;
  }

  private static authorized(binding: PairState | undefined, principal: WorkerPrincipal, studio: boolean): boolean {
    return this.paired(binding) && binding.organizationID === principal.organizationID &&
      (studio ? binding.studioGrant : binding.remoteGrant) === principal.grant;
  }

  private async prepare(principal: WorkerPrincipal): Promise<Response> {
    const secret = crypto.randomUUID().replaceAll('-', '') + crypto.randomUUID().replaceAll('-', '');
    const digest = await Protocol.digest(secret);

    return this.state.storage.transaction(async (storage) => {
      const binding = await storage.get<PairState>('binding');

      if (WorkerBridgeChannel.paired(binding)) {
        return WorkerBridgeChannel.failure('A device is already paired. Revoke it before pairing another.', 409);
      }

      await storage.put<PairState>('binding', {
        organizationID: principal.organizationID, remoteGrant: principal.grant,
        digest, expiresAt: Date.now() + 300_000,
      });

      return WorkerBridgeChannel.response({ secret });
    });
  }

  private async pair(principal: WorkerPrincipal, secret: unknown): Promise<Response> {
    if (typeof secret !== 'string' || !/^[a-f0-9]{64}$/.test(secret)) {
      return WorkerBridgeChannel.failure('Invalid pairing code.', 403);
    }

    const digest = await Protocol.digest(secret);

    return this.state.storage.transaction(async (storage) => {
      const binding = await storage.get<PairState>('binding');

      if (!binding || WorkerBridgeChannel.paired(binding) || binding.expiresAt <= Date.now() ||
          binding.organizationID !== principal.organizationID || binding.digest !== digest) {
        return WorkerBridgeChannel.failure('Pairing is invalid, expired or belongs to another Organization.', 403);
      }

      await storage.put<PairState>('binding', {
        organizationID: binding.organizationID, remoteGrant: binding.remoteGrant, studioGrant: principal.grant,
        pairID: crypto.randomUUID(),
      });

      return WorkerBridgeChannel.response({ paired: true });
    });
  }

  private markOffline(): void {
    this.lastSeen = 0;
    this.catalog = [];
  }

  private online(): boolean {
    return this.requests.isExecuting || Date.now() - this.lastSeen < 30_000;
  }

  private dispatch(): Response {
    const request = this.requests.dispatch((name) => this.catalog.some((tool) => tool.name === name));

    return WorkerBridgeChannel.response({ request });
  }

  private poll(body: Record<string, unknown>): Promise<Response> | Response {
    if (this.waiting || this.requests.isExecuting) {
      return WorkerBridgeChannel.failure('Another Studio exchange is active.', 409);
    }

    this.catalog = Protocol.catalog(body.tools);
    this.lastSeen = Date.now();

    if (this.requests.hasActive) {
      return this.dispatch();
    }

    return new Promise<Response>((finish) => {
      const timer = setTimeout(() => {
        this.waiting = undefined;
        finish(WorkerBridgeChannel.response({ request: null }));
      }, 20_000);

      this.waiting = { finish, timer };
    });
  }

  private enqueue(name: string, args: Record<string, unknown>): Promise<Response> | Response {
    if (!this.online()) {
      return WorkerBridgeChannel.failure('Studio is offline. Request was not dispatched.', 503);
    }

    if (!Protocol.argumentsAllowed(name, args) || !this.catalog.some((tool) => tool.name === name)) {
      return WorkerBridgeChannel.failure('This Worker tool is not currently authorized or available.', 403);
    }

    const request: WorkerRequest = { requestID: crypto.randomUUID(), name, arguments: args };
    const outcome = this.requests.enqueue(request);

    if (this.waiting) {
      const studio = this.waiting;
      this.waiting = undefined;
      clearTimeout(studio.timer);
      studio.finish(this.dispatch());
    }

    return outcome.then((value) => 'error' in value
      ? WorkerBridgeChannel.failure(value.error, value.status)
      : WorkerBridgeChannel.response(value.result));
  }

  private async call(body: Record<string, unknown>, principal: WorkerPrincipal, binding: PairState | undefined): Promise<Response> {
    const name = body.name;
    const args = body.arguments;

    if (typeof name !== 'string' || !Protocol.publicTool(name) || !Protocol.argumentsAllowed(name, args)) {
      return WorkerBridgeChannel.failure('This Worker tool is not currently authorized or available.', 403);
    }

    if (name !== Protocol.attachmentPrepare) {
      return this.enqueue(name, args);
    }

    if (!this.catalog.some((tool) => tool.name === Protocol.attachmentUpload)) {
      return WorkerBridgeChannel.failure('Native attachment upload is not currently available.', 403);
    }

    const response = await this.enqueue(name, args);
    if (!response.ok) {
      return response;
    }

    const result: unknown = await response.json();
    if (!Protocol.object(result) || result.isError === true) {
      return WorkerBridgeChannel.response(result);
    }

    // Bind the upload to the same OAuth pairing that authorized preparation.
    const prepared = await this.state.storage.transaction(async (storage) => {
      const current = await storage.get<PairState>('binding');
      if (!WorkerBridgeChannel.authorized(current, principal, false) ||
          !WorkerBridgeChannel.paired(binding) || !WorkerBridgeChannel.paired(current) ||
          binding.studioGrant !== current.studioGrant || binding.pairID !== current.pairID) {
        return undefined;
      }

      return WorkerAttachmentUploads.reserve(storage, args, result);
    });

    if (!prepared) {
      return WorkerBridgeChannel.failure('Workbench authorization changed before attachment preparation completed.', 403);
    }

    return WorkerBridgeChannel.response({
      content: [{ type: 'text', text: JSON.stringify(prepared) }], structuredContent: prepared,
    });
  }

  private async upload(request: Request): Promise<Response> {
    const token = new URL(request.url).searchParams.get('token');
    if (request.method !== 'POST' || request.headers.has('origin')) {
      return WorkerBridgeChannel.failure('Attachment uploads require a private POST.', 403);
    }

    if (!token || !WorkerAttachmentUploads.tokenPattern.test(token)) {
      return WorkerBridgeChannel.failure('Invalid or expired attachment upload.', 401);
    }

    const reserved = await this.state.storage.transaction(async (storage) => {
      const binding = await storage.get<PairState>('binding');
      if (!WorkerBridgeChannel.paired(binding)) {
        return undefined;
      }

      const reservation = await WorkerAttachmentUploads.take(storage, token);

      return reservation && { binding, reservation };
    });

    if (!reserved) {
      return WorkerBridgeChannel.failure('Invalid or expired attachment upload.', 401);
    }

    const { binding, reservation } = reserved;
    let data: string;
    try {
      data = await WorkerAttachmentUploads.read(request, reservation);
    } catch (error) {
      WorkerBridgeChannel.logger.exception('attachment_body_rejected', error);
      return WorkerBridgeChannel.failure('Upload does not match the prepared file. Prepare a new upload.', 400);
    }

    const current = await this.state.storage.get<PairState>('binding');
    if (!WorkerBridgeChannel.paired(current) || current.organizationID !== binding.organizationID ||
        current.remoteGrant !== binding.remoteGrant || current.studioGrant !== binding.studioGrant ||
        current.pairID !== binding.pairID) {
      return WorkerBridgeChannel.failure('Workbench authorization changed.', 403);
    }

    const response = await this.enqueue(Protocol.attachmentUpload, {
      assistantIdentity: reservation.assistantIdentity, uploadTicket: reservation.uploadTicket, data,
    });
    if (!response.ok) {
      return response;
    }

    const result: unknown = await response.json();
    const uploaded = Protocol.object(result) ? result.structuredContent : undefined;
    if (!Protocol.object(result) || result.isError === true || !Protocol.object(uploaded) ||
        uploaded.uploaded !== true || uploaded.sizeBytes !== reservation.sizeBytes ||
        uploaded.mimeType !== reservation.mimeType) {
      return WorkerBridgeChannel.failure('Native upload failed or could not be confirmed. Prepare a new upload.', 502);
    }

    return WorkerBridgeChannel.response({ attachmentId: reservation.attachmentId,
      mimeType: reservation.mimeType, sizeBytes: reservation.sizeBytes, status: 'uploaded' }, 201);
  }

  private result(body: Record<string, unknown>): Response {
    if (!this.requests.matches(body.requestID)) {
      return WorkerBridgeChannel.failure('The request is no longer active; inspect the original job before retrying.', 409);
    }

    if (!Protocol.validResult(body.result)) {
      return WorkerBridgeChannel.failure('Invalid Worker tool result.', 400);
    }

    this.lastSeen = Date.now();
    this.requests.complete(body.result);

    return WorkerBridgeChannel.response({ accepted: true });
  }

  private async revoke(principal: WorkerPrincipal, studio: boolean): Promise<Response> {
    const revoked = await this.state.storage.transaction(async (storage) => {
      const binding = await storage.get<PairState>('binding');

      if (!binding) {
        return true;
      }

      if (studio ? !WorkerBridgeChannel.authorized(binding, principal, true) :
          binding.organizationID !== principal.organizationID || binding.remoteGrant !== principal.grant) {
        return false;
      }

      await storage.delete('binding');
      await storage.delete(WorkerAttachmentUploads.storageKey);

      return true;
    });

    if (!revoked) {
      return WorkerBridgeChannel.failure('Worker device is not paired with this authorization.', 403);
    }

    if (this.waiting) {
      clearTimeout(this.waiting.timer);
      this.waiting.finish(WorkerBridgeChannel.failure('Device authorization revoked.', 403));
      this.waiting = undefined;
    }

    this.requests.revoke();
    this.markOffline();

    return WorkerBridgeChannel.response({ revoked: true });
  }

  async fetch(request: Request): Promise<Response> {
    try {
      if (new URL(request.url).pathname === '/attachment') {
        return await this.upload(request);
      }

      const body = await request.json() as Record<string, unknown>;
      const principal = body.principal as WorkerPrincipal;
      const operation = new URL(request.url).pathname;

      if (operation === '/prepare') {
        return await this.prepare(principal);
      }

      if (operation === '/pair') {
        return await this.pair(principal, body.secret);
      }

      const studio = ['/poll', '/result', '/studio-revoke'].includes(operation);

      if (operation === '/revoke' || operation === '/studio-revoke') {
        return await this.revoke(principal, studio);
      }

      const binding = await this.state.storage.get<PairState>('binding');
      const authorized = WorkerBridgeChannel.authorized(binding, principal, studio);

      if (operation === '/catalog' && !studio) {
        return WorkerBridgeChannel.response({
          paired: authorized, online: authorized && this.online(),
          tools: authorized && this.online() ? this.catalog : [],
        });
      }

      if (!authorized) {
        return WorkerBridgeChannel.failure('Worker device is not paired with this authorization.', 403);
      }

      switch (operation) {
        case '/poll': return this.poll(body);
        case '/call': return await this.call(body, principal, binding);
        case '/result': return this.result(body);
        default: return WorkerBridgeChannel.failure('Unknown Worker channel operation.', 404);
      }
    } catch (error) {
      WorkerBridgeChannel.logger.exception('channel_failed', error);

      return WorkerBridgeChannel.failure('Worker channel operation failed.', 502);
    }
  }
}
