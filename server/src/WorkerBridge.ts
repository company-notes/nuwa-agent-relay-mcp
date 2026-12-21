import { WorkerPoll } from './WorkerPoll';
import type { CallToolResult } from '@modelcontextprotocol/server';
import { AddressAPIClient, APIError } from './APIClients';
import type { WorkerBridgeNamespace } from './Env';
import { WorkerBridgeProtocol as Protocol, type WorkerPrincipal, type WorkerTool } from './WorkerBridgeProtocol';

type WorkerCatalog = { paired: boolean; online: boolean; connectionID: string; tools: WorkerTool[] };

/** Authenticated routing between Remote MCP and an explicitly paired Studio. */
export class WorkerBridge {
  private principal?: Promise<WorkerPrincipal>;
  private connection?: Promise<string>;

  constructor(private readonly channels: WorkerBridgeNamespace, private readonly address: AddressAPIClient) {}

  static attachmentRoute(path: string): string | undefined {
    return /^\/worker-attachments\/([a-f0-9]{64})$/.exec(path)?.[1];
  }

  static async handleAttachment(request: Request, channels: WorkerBridgeNamespace, route: string): Promise<Response> {
    if (request.method !== 'POST' || request.headers.has('origin')) {
      return Response.json({ error: 'Attachment uploads require a private POST.' }, { status: 403 });
    }

    const token = new URL(request.url).searchParams.get('token');
    if (!token || !/^[a-f0-9]{64}$/.test(token)) {
      return Response.json({ error: 'Invalid or expired attachment upload.' }, { status: 401 });
    }

    const target = new URL('https://worker-channel.internal/attachment');
    target.searchParams.set('token', token);
    const forwarded = new Request(target, request);
    forwarded.headers.delete('authorization');
    forwarded.headers.delete('cookie');

    const channel = channels.get(channels.idFromName(route));

    return channel.fetch(forwarded);
  }

  static handles(path: string): boolean {
    return ['/worker-bridge/pair', '/worker-bridge/poll', '/worker-bridge/result',
      '/worker-bridge/revoke'].includes(path);
  }

  private async identity(): Promise<WorkerPrincipal> {
    this.principal ??= this.address.workerPrincipal();

    return this.principal;
  }

  private static route(principal: WorkerPrincipal): Promise<string> {
    return Protocol.digest(JSON.stringify(['worker-bridge', principal.organizationID, principal.grant]));
  }

  private connectionID(): Promise<string> {
    this.connection ??= this.identity().then(WorkerBridge.route);

    return this.connection;
  }

  private async exchange(route: string, operation: string, body: Record<string, unknown>): Promise<Response> {
    const principal = await this.identity();
    const channel = this.channels.get(this.channels.idFromName(route));

    const payload = JSON.stringify({ ...body, principal });

    if (payload.length > Protocol.maxSize) {
      throw new APIError(413, 'worker_request_too_large', 'Worker exchange exceeds the supported size.');
    }

    const response = await channel.fetch(new Request('https://worker-channel.internal/' + operation, {
      method: 'POST', body: payload,
    }));
    const ticket = response.headers.get(WorkerPoll.header);

    return operation === 'poll' && ticket ? WorkerPoll.receive(channel, ticket) : response;
  }

  private async remote(operation: string, body: Record<string, unknown> = {}): Promise<Record<string, unknown>> {
    const response = await this.exchange(await this.connectionID(), operation, body);
    const value = await response.json() as Record<string, unknown>;

    if (!response.ok) {
      throw new APIError(response.status, 'worker_bridge_failed', String(value.error));
    }

    return value;
  }

  async prepare(): Promise<{ pairingCode: string; expiresInSeconds: number }> {
    const route = await this.connectionID();
    const value = await this.remote('prepare');

    return { pairingCode: route + '.' + String(value.secret), expiresInSeconds: 300 };
  }

  async catalog(): Promise<WorkerCatalog> {
    const data = await this.remote('catalog');

    const catalog = Protocol.catalog(data.tools);
    const canUpload = catalog.some((tool) => tool.name === Protocol.attachmentUpload);
    const tools = catalog.filter((tool) => Protocol.publicTool(tool.name) &&
      (tool.name !== Protocol.attachmentPrepare || canUpload));

    return { paired: data.paired === true, online: data.online === true,
      connectionID: await this.connectionID(), tools };
  }

  async revoke(): Promise<unknown> {
    return this.remote('revoke');
  }

  async call(name: string, args: Record<string, unknown>, requestURL: string): Promise<CallToolResult> {
    if (!Protocol.publicTool(name) || !Protocol.argumentsAllowed(name, args)) {
      throw new APIError(403, 'worker_scope_denied', 'Tool or arguments are outside the approved Worker scope.');
    }

    const result = await this.remote('call', { name, arguments: args });

    if (!Protocol.validResult(result)) {
      throw new APIError(502, 'worker_result_invalid', 'Worker returned an invalid tool response.');
    }

    if (name === Protocol.attachmentPrepare && result.isError !== true) {
      const data = result.structuredContent;
      if (!Protocol.object(data) || typeof data.uploadToken !== 'string' || !/^[a-f0-9]{64}$/.test(data.uploadToken)) {
        throw new APIError(502, 'worker_attachment_invalid', 'Workbench did not return a valid upload capability.');
      }

      const { uploadToken, ...metadata } = data;
      const uploadURL = new URL('/worker-attachments/' + await this.connectionID(), requestURL);
      uploadURL.searchParams.set('token', uploadToken);
      const prepared = { ...metadata, uploadUrl: uploadURL.href };

      return { content: [{ type: 'text', text: JSON.stringify(prepared) }], structuredContent: prepared };
    }

    return result;
  }

  async handleStudio(request: Request): Promise<Response> {
    if (request.method !== 'POST' || request.headers.has('origin')) {
      throw new APIError(403, 'worker_studio_request_denied', 'Studio requires a private authenticated POST.');
    }

    const raw = await request.text();

    if (raw.length > Protocol.maxSize) {
      throw new APIError(413, 'worker_request_too_large', 'Worker exchange exceeds the supported size.');
    }

    const body: unknown = JSON.parse(raw);

    if (!Protocol.object(body) || typeof body.route !== 'string' || !/^[a-f0-9]{64}$/.test(body.route)) {
      throw new APIError(400, 'worker_route_invalid', 'Invalid Studio pairing route.');
    }

    const operation = new URL(request.url).pathname.split('/').at(-1)!;

    return this.exchange(body.route, operation === 'revoke' ? 'studio-revoke' : operation, body);
  }
}
