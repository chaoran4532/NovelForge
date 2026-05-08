import { requestUrl } from "obsidian";

import { NovelForgeSettings, TracePayload } from "./types";
import { trimTrailingSlash } from "./utils";

export class NovelForgeApi {
  constructor(private readonly settings: NovelForgeSettings) {}

  async getJson(path: string): Promise<Record<string, any>> {
    const response = await requestUrl({
      url: `${trimTrailingSlash(this.settings.serverUrl)}${path}`,
      method: "GET",
      headers: this.buildHeaders(),
    });
    return response.json;
  }

  async postJson(path: string, body: Record<string, any>): Promise<Record<string, any>> {
    const response = await requestUrl({
      url: `${trimTrailingSlash(this.settings.serverUrl)}${path}`,
      method: "POST",
      headers: {
        ...this.buildHeaders(),
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
    });
    return response.json;
  }

  async getTrace(traceId: string): Promise<TracePayload> {
    return this.postJson("/trace/get", { trace_id: traceId }) as Promise<TracePayload>;
  }

  private buildHeaders(): Record<string, string> {
    const headers: Record<string, string> = {};
    if (this.settings.serverApiKey.trim()) {
      headers["X-NovelForge-Key"] = this.settings.serverApiKey.trim();
    }
    return headers;
  }
}
