import { McpServer } from '@modelcontextprotocol/server';
import * as z from 'zod/v4';

import { APIError } from './APIClients';
import { Logger } from './Logger';
import type { WorkContext } from './WorkContext';

type ToolArguments = Record<string, unknown>;
type ToolSchema = Record<string, z.ZodType>;

export abstract class MCPToolSet {
  private static readonly logger = Logger.forModule('mcp.tools');
  protected constructor(protected readonly server: McpServer, private readonly workContext?: WorkContext) {}

  protected register(
    name: string,
    description: string,
    inputSchema: ToolSchema,
    action: (argumentsValue: ToolArguments) => Promise<unknown>,
  ): void {
    this.server.registerTool(name, { description, inputSchema }, async (parameters, context) => {
      try {
        this.workContext?.bind(context.mcpReq._meta);
        const value = await action(parameters);

        return {
          content: [{ type: 'text' as const, text: JSON.stringify(value, null, 2) }],
        };
      } catch (error) {
        // APIError contains a known backend failure; never expose arbitrary
        // exception messages from fetch or unrelated runtime code to MCP tools.
        MCPToolSet.logger.exception('tool_execution_failed', error, { tool: name });

        const diagnostic = error instanceof APIError
          ? { code: error.code, status: error.status, message: error.message }
          : { code: 'unexpected_backend_failure', status: 500, message: 'Unexpected backend service failure.' };

        return {
          isError: true,
          content: [{ type: 'text' as const, text: JSON.stringify(diagnostic, null, 2) }],
        };
      }
    });
  }
}
