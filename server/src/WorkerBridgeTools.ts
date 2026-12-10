import { fromJsonSchema, type McpServer } from '@modelcontextprotocol/server';

import { APIError } from './APIClients';
import { Logger } from './Logger';
import { MCPToolSet } from './ToolSet';
import { WorkerBridge } from './WorkerBridge';
import { WorkerPairingPage } from './WorkerPairingPage';
import { WorkerBridgeProtocol as Protocol, type WorkerTool } from './WorkerBridgeProtocol';

export class WorkerBridgeTools extends MCPToolSet {
  private static readonly bridgeLogger = Logger.forModule('worker.tools');

  constructor(server: McpServer, private readonly bridge: WorkerBridge) {
    super(server);
  }

  private static readonly workbenchDiscovery = 'Worker Workbench (personal workbench / 個人工作台) uses the existing worker_*, work_* and fleet_* MCP tools; no workbench_* tools are required. ';

  private static readonly ownerHandoff = 'Never use Computer Use, your own browser, remote desktop, xdg-open or form submission for Worker Workbench authorization. ' +
    'The owner opens the clickable authorizationURL on their actual Windows workbench computer. ' +
    'Use Worker Workbench and Work Delegation in user-facing messages (Traditional Chinese: 個人工作台 and 工作委派). Label the authorization link 連接個人工作台 in Chinese or Connect Worker Workbench in English; name a new completion Routine 工作台完成通知 or Worker Workbench completion notifications. Reuse existing verified receivers and Routines, regardless of their original display names. ' +
    WorkerBridgeTools.workbenchDiscovery +
    'On an explicit connection request, prepare your own stable assistant identity and native receiver before handing off. ' +
    'Rakazo: use schedule_list and schedule_create (webhook-only, on: { webhook: true }) to create or verify your own Routine even if the workbench is paired but offline. ' +
    'OpenMausBot and GrokBot likewise use their own native webhook receiver. A Bot identity requires type, platform, botId. Never use Agent Address manual mode for these Bots. ' +
    'In chat give the owner the clickable authorizationURL, complete actual assistantIdentity JSON, exact Webhook URL and the key header and location in the native management UI; never ask for the key in chat. Provide the one-time pairingCode if unpaired, or the exact connectionID from status if paired. A connectionID selects an already authorized connection, not a credential. Never reuse another connection. The local owner alone may explicitly approve cross-connection Job continuation; the default is isolated. ' +
    'If receiver creation is blocked, report the actual blocker instead of giving an incomplete handoff. ' +
    'Only clients without a Bot ID and without webhook capability use Agent Address manual mode.';

  async install(request: Request): Promise<void> {
    this.register('worker_provider_pair', WorkerBridgeTools.ownerHandoff + ' Only when the workbench is unpaired, create a five-minute code after preparing the receiver. ' +
      'Give pairingCode separately in chat, not in the URL. Verify workbench online and this assistant registered, and for Bots enabled, after owner authorization.', {},
      async () => ({
        ...await this.bridge.prepare(),
        authorizationURL: WorkerPairingPage.authorizationURL(request.url),
        authorizationInstructions: WorkerBridgeTools.ownerHandoff + ' Provide pairingCode separately to the owner.',
      }));
    this.register('worker_provider_status', WorkerBridgeTools.ownerHandoff +
      ' Read paired Studio and current workbench tools. During Skill installation check connectivity only. On explicit connection, check your own registration if online. ' +
      'If paired but offline, registration is unknown; prepare the receiver and give the owner the complete handoff without re-pairing. If already known registered, restore the service. ' +
      'If paired, do not request another pairing code.', {},
      async () => {
        const state = await this.bridge.catalog();
        const pairingGuidance = state.paired
          ? ' Workbench already paired: give the owner this connectionID; do not request another pairing code.'
          : ' Workbench unpaired: after preparing the receiver, call worker_provider_pair.';
        const onlineGuidance = state.online
          ? ' Check worker_notification_status({assistantIdentity}) before deciding whether owner authorization is needed.'
          : ' Workbench offline: registration cannot be checked. Native receiver preparation is independent of workbench availability.';

        return { paired: state.paired, online: state.online, tools: state.tools.map((tool) => tool.name), connectionID: state.connectionID,
          authorizationURL: WorkerPairingPage.authorizationURL(request.url),
          authorizationInstructions: WorkerBridgeTools.ownerHandoff + pairingGuidance + onlineGuidance };
      });
    this.register('worker_provider_revoke', 'Worker Workbench: Revoke this OAuth connection\'s paired Studio. Requires owner approval.', {},
      () => this.bridge.revoke());

    if (request.method !== 'POST') {
      return;
    }

    let message: unknown;

    try {
      message = await request.json();
    } catch (error) {
      WorkerBridgeTools.bridgeLogger.exception('invalid_mcp_request', error);
      return; // The MCP transport owns malformed request handling.
    }

    if (!Protocol.object(message)) {
      return;
    }

    const name = Protocol.object(message.params) ? message.params.name : undefined;
    const workerCall = message.method === 'tools/call' && typeof name === 'string' && Protocol.publicTool(name);

    if (message.method !== 'tools/list' && !workerCall) {
      return;
    }

    let tools: WorkerTool[];

    try {
      tools = (await this.bridge.catalog()).tools;
    } catch (error) {
      WorkerBridgeTools.bridgeLogger.exception('worker_catalog_unavailable', error);
      tools = [];
    }

    const canAttach = tools.some((tool) => tool.name === Protocol.attachmentPrepare);

    for (const tool of tools) {
      const description = canAttach && ['work_start', 'work_continue'].includes(tool.name)
        ? tool.description + ' For remote screenshots, call worker_attachment_prepare with your assistantIdentity, POST the original bytes to the returned HTTPS uploadUrl and use its confirmed attachmentId. FFL is not required.'
        : tool.description;
      this.installTool({ ...tool, description }, request.url);
    }

    if (workerCall && !tools.some((tool) => tool.name === name)) {
      this.installTool({
        name: name as string, description: 'Paired workbench tool currently unavailable.',
        inputSchema: { type: 'object', additionalProperties: true },
      }, request.url);
    }
  }

  private installTool(tool: WorkerTool, requestURL: string): void {
    this.server.registerTool(tool.name, {
      description: tool.description.includes('Worker Workbench') ? tool.description :
        WorkerBridgeTools.workbenchDiscovery + tool.description,
      inputSchema: fromJsonSchema<Record<string, unknown>>(tool.inputSchema),
    }, async (args) => {
      try {
        return await this.bridge.call(tool.name, args, requestURL);
      } catch (error) {
        WorkerBridgeTools.bridgeLogger.exception('worker_call_failed', error, { tool: tool.name });

        return Protocol.error(error instanceof APIError ? error.message : 'Workbench operation could not be confirmed.');
      }
    });
  }
}
