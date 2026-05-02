import { App, normalizePath, TFile } from "obsidian";

import { AgentFileAction } from "./types";

export const TOOL_WRITE = "Write";
export const TOOL_EDIT = "Edit";
export const TOOL_APPLY_PATCH = "apply_patch";
export const TOOL_CREATE_FOLDER = "CreateFolder";
export const TOOL_DELETE = "Delete";

export type NovelForgeWriteToolName =
  | typeof TOOL_WRITE
  | typeof TOOL_EDIT
  | typeof TOOL_APPLY_PATCH
  | typeof TOOL_CREATE_FOLDER
  | typeof TOOL_DELETE;

export interface DiffLine {
  type: "equal" | "insert" | "delete";
  text: string;
  oldLineNum?: number;
  newLineNum?: number;
}

export interface DiffStats {
  added: number;
  removed: number;
}

export interface ToolDiffData {
  filePath: string;
  diffLines: DiffLine[];
  stats: DiffStats;
}

export interface NovelForgeToolCall {
  id: string;
  name: NovelForgeWriteToolName;
  input: Record<string, unknown>;
  status: "running" | "completed" | "error" | "blocked";
  result?: string;
  diffData?: ToolDiffData;
  sourceAction: AgentFileAction;
}

export interface ApplyActionResult {
  ok: boolean;
  message: string;
  toolCall: NovelForgeToolCall;
}

interface ApplyPatchFileDiff extends ToolDiffData {
  operation: "add" | "update" | "delete";
  movedTo?: string;
}

export function actionToToolCall(action: AgentFileAction): NovelForgeToolCall {
  const toolCall: NovelForgeToolCall = {
    id: action.action_id,
    name: toolNameForAction(action),
    input: inputForAction(action),
    status: "running",
    sourceAction: action,
  };
  toolCall.diffData = diffFromToolInput(toolCall);
  return toolCall;
}

export function authorizationKeyForAction(action: AgentFileAction): string {
  const toolCall = actionToToolCall(action);
  if (toolCall.name === TOOL_DELETE) {
    return `${toolCall.name}:${toolCall.input.file_path ?? action.target_path}`;
  }
  return toolCall.name;
}

export async function applyFileAction(app: App, action: AgentFileAction): Promise<ApplyActionResult> {
  const toolCall = actionToToolCall(action);
  return executeWriteTool(app, toolCall);
}

export async function executeWriteTool(app: App, toolCall: NovelForgeToolCall): Promise<ApplyActionResult> {
  try {
    let message: string;
    if (toolCall.name === TOOL_WRITE) {
      message = await executeWrite(app, toolCall);
    } else if (toolCall.name === TOOL_EDIT) {
      message = await executeEdit(app, toolCall);
    } else if (toolCall.name === TOOL_APPLY_PATCH) {
      message = await executeApplyPatch(app, toolCall);
    } else if (toolCall.name === TOOL_CREATE_FOLDER) {
      message = await executeCreateFolder(app, toolCall);
    } else {
      message = await executeDelete(app, toolCall);
    }
    toolCall.status = "completed";
    toolCall.result = message;
    return { ok: true, message, toolCall };
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    toolCall.status = "error";
    toolCall.result = message;
    return { ok: false, message, toolCall };
  }
}

export function getToolSummary(toolCall: NovelForgeToolCall): string {
  const path = typeof toolCall.input.file_path === "string" ? toolCall.input.file_path : "";
  if (!path) {
    return toolCall.name;
  }
  const normalized = path.replace(/\\/g, "/");
  return normalized.split("/").pop() || normalized;
}

function toolNameForAction(action: AgentFileAction): NovelForgeWriteToolName {
  if (action.type === "modify_file") {
    return TOOL_EDIT;
  }
  if (action.type === "create_file") {
    return TOOL_WRITE;
  }
  if (action.type === "create_folder") {
    return TOOL_CREATE_FOLDER;
  }
  return TOOL_DELETE;
}

function inputForAction(action: AgentFileAction): Record<string, unknown> {
  if (action.type === "modify_file") {
    return {
      file_path: action.target_path,
      old_string: action.old_text ?? "",
      new_string: action.new_text ?? "",
      replace_all: false,
      description: action.summary,
      risk: action.risk,
    };
  }
  if (action.type === "create_file") {
    return {
      file_path: action.target_path,
      content: action.content ?? "",
      description: action.summary,
      risk: action.risk,
    };
  }
  if (action.type === "create_folder") {
    return {
      file_path: action.target_path,
      description: action.summary,
      risk: action.risk,
    };
  }
  return {
    file_path: action.target_path,
    description: action.summary,
    risk: action.risk,
  };
}

async function executeWrite(app: App, toolCall: NovelForgeToolCall): Promise<string> {
  const targetPath = getSafeToolPath(toolCall);
  const content = stringInput(toolCall, "content");
  await ensureParentFolders(app, targetPath);

  const existing = app.vault.getAbstractFileByPath(targetPath);
  if (existing instanceof TFile) {
    await app.vault.modify(existing, content);
    return `Wrote ${targetPath}`;
  }
  if (existing) {
    throw new Error(`Path exists and is not a file: ${targetPath}`);
  }

  await app.vault.create(targetPath, content);
  return `Wrote ${targetPath}`;
}

async function executeEdit(app: App, toolCall: NovelForgeToolCall): Promise<string> {
  const targetPath = getSafeToolPath(toolCall);
  const file = getFile(app, targetPath);
  if (!file) {
    throw new Error(`File not found: ${targetPath}`);
  }

  const oldString = stringInput(toolCall, "old_string");
  const newString = stringInput(toolCall, "new_string");
  const replaceAll = toolCall.input.replace_all === true;
  if (!oldString) {
    throw new Error("Edit tool is missing old_string.");
  }

  const content = await app.vault.read(file);
  if (!content.includes(oldString)) {
    throw new Error("Target text was not found.");
  }

  let updated: string;
  if (replaceAll) {
    updated = content.split(oldString).join(newString);
  } else {
    const first = content.indexOf(oldString);
    if (content.indexOf(oldString, first + oldString.length) >= 0) {
      throw new Error("Target text is not unique. Set replace_all to true to replace every match.");
    }
    updated = content.slice(0, first) + newString + content.slice(first + oldString.length);
  }

  await app.vault.modify(file, updated);
  return `Edited ${targetPath}`;
}

async function executeCreateFolder(app: App, toolCall: NovelForgeToolCall): Promise<string> {
  const targetPath = getSafeToolPath(toolCall);
  await ensureFolder(app, targetPath);
  return `Created folder ${targetPath}`;
}

async function executeDelete(app: App, toolCall: NovelForgeToolCall): Promise<string> {
  const targetPath = getSafeToolPath(toolCall);
  const file = getFile(app, targetPath);
  if (!file) {
    throw new Error(`File not found: ${targetPath}`);
  }
  await app.vault.trash(file, true);
  return `Deleted ${targetPath}`;
}

async function executeApplyPatch(app: App, toolCall: NovelForgeToolCall): Promise<string> {
  const patchText = stringInput(toolCall, "patch");
  const diffs = parseApplyPatchDiffs(patchText);
  if (diffs.length === 0) {
    throw new Error("apply_patch input contains no file diffs.");
  }

  for (const diff of diffs) {
    if (diff.operation === "add") {
      await applyPatchAdd(app, diff, patchText);
    } else if (diff.operation === "delete") {
      await applyPatchDelete(app, diff);
    } else {
      await applyPatchUpdate(app, diff, patchText);
    }
  }
  return `Applied patch to ${diffs.length} file${diffs.length === 1 ? "" : "s"}`;
}

async function applyPatchAdd(app: App, diff: ApplyPatchFileDiff, patchText: string) {
  const targetPath = safeVaultPath(diff.filePath);
  if (!targetPath) {
    throw new Error(`Invalid vault path: ${diff.filePath}`);
  }
  if (app.vault.getAbstractFileByPath(targetPath)) {
    throw new Error(`Path already exists: ${targetPath}`);
  }
  await ensureParentFolders(app, targetPath);
  await app.vault.create(targetPath, addedContentFromDiff(diff, patchText));
}

async function applyPatchDelete(app: App, diff: ApplyPatchFileDiff) {
  const targetPath = safeVaultPath(diff.filePath);
  if (!targetPath) {
    throw new Error(`Invalid vault path: ${diff.filePath}`);
  }
  const file = getFile(app, targetPath);
  if (!file) {
    throw new Error(`File not found: ${targetPath}`);
  }
  await app.vault.trash(file, true);
}

async function applyPatchUpdate(app: App, diff: ApplyPatchFileDiff, patchText: string) {
  const targetPath = safeVaultPath(diff.filePath);
  if (!targetPath) {
    throw new Error(`Invalid vault path: ${diff.filePath}`);
  }
  const file = getFile(app, targetPath);
  if (!file) {
    throw new Error(`File not found: ${targetPath}`);
  }

  const content = await app.vault.read(file);
  const oldText = diff.diffLines
    .filter((line) => line.type !== "insert")
    .map((line) => line.text)
    .join("\n");
  const newText = diff.diffLines
    .filter((line) => line.type !== "delete")
    .map((line) => line.text)
    .join("\n");
  const first = content.indexOf(oldText);
  if (first < 0) {
    throw new Error(`Patch context was not found in ${targetPath}.`);
  }
  if (content.indexOf(oldText, first + oldText.length) >= 0) {
    throw new Error(`Patch context is not unique in ${targetPath}.`);
  }

  await app.vault.modify(file, content.slice(0, first) + newText + content.slice(first + oldText.length));
  if (diff.movedTo) {
    const movedPath = safeVaultPath(diff.movedTo);
    if (!movedPath) {
      throw new Error(`Invalid move path: ${diff.movedTo}`);
    }
    await ensureParentFolders(app, movedPath);
    await app.fileManager.renameFile(file, movedPath);
  }
  void patchText;
}

export function diffFromToolInput(toolCall: NovelForgeToolCall): ToolDiffData | undefined {
  const filePath = typeof toolCall.input.file_path === "string" ? toolCall.input.file_path : "file";

  if (toolCall.name === TOOL_EDIT) {
    const oldStr = toolCall.input.old_string;
    const newStr = toolCall.input.new_string;
    if (typeof oldStr === "string" && typeof newStr === "string") {
      const diffLines: DiffLine[] = [];
      let oldLineNum = 1;
      for (const line of oldStr.split("\n")) {
        diffLines.push({ type: "delete", text: line, oldLineNum: oldLineNum++ });
      }
      let newLineNum = 1;
      for (const line of newStr.split("\n")) {
        diffLines.push({ type: "insert", text: line, newLineNum: newLineNum++ });
      }
      return { filePath, diffLines, stats: countLineChanges(diffLines) };
    }
  }

  if (toolCall.name === TOOL_WRITE) {
    const content = toolCall.input.content;
    if (typeof content === "string") {
      const diffLines = content.split("\n").map((text, index) => ({
        type: "insert" as const,
        text,
        newLineNum: index + 1,
      }));
      return { filePath, diffLines, stats: countLineChanges(diffLines) };
    }
  }

  if (toolCall.name === TOOL_APPLY_PATCH) {
    const patch = toolCall.input.patch;
    if (typeof patch === "string") {
      const [firstDiff] = parseApplyPatchDiffs(patch);
      return firstDiff;
    }
  }

  if (toolCall.name === TOOL_DELETE) {
    return {
      filePath,
      diffLines: [{ type: "delete", text: filePath, oldLineNum: 1 }],
      stats: { added: 0, removed: 1 },
    };
  }

  if (toolCall.name === TOOL_CREATE_FOLDER) {
    return {
      filePath,
      diffLines: [{ type: "insert", text: filePath, newLineNum: 1 }],
      stats: { added: 1, removed: 0 },
    };
  }

  return undefined;
}

export function countLineChanges(diffLines: DiffLine[]): DiffStats {
  let added = 0;
  let removed = 0;
  for (const line of diffLines) {
    if (line.type === "insert") {
      added += 1;
    } else if (line.type === "delete") {
      removed += 1;
    }
  }
  return { added, removed };
}

export function parseApplyPatchDiffs(patchText: string): ApplyPatchFileDiff[] {
  if (!patchText.trim()) {
    return [];
  }

  const fileDiffs: ApplyPatchFileDiff[] = [];
  const lines = patchText.split(/\r?\n/);
  let current: {
    filePath: string;
    operation: ApplyPatchFileDiff["operation"];
    movedTo?: string;
    rawLines: string[];
  } | null = null;

  const flushCurrent = () => {
    if (!current) {
      return;
    }
    fileDiffs.push(buildApplyPatchFileDiff(current));
    current = null;
  };

  for (const line of lines) {
    if (line.startsWith("*** Begin Patch") || line.startsWith("*** End Patch")) {
      continue;
    }
    if (line.startsWith("*** Add File: ")) {
      flushCurrent();
      current = { filePath: line.slice("*** Add File: ".length).trim(), operation: "add", rawLines: [] };
      continue;
    }
    if (line.startsWith("*** Update File: ")) {
      flushCurrent();
      current = { filePath: line.slice("*** Update File: ".length).trim(), operation: "update", rawLines: [] };
      continue;
    }
    if (line.startsWith("*** Delete File: ")) {
      flushCurrent();
      fileDiffs.push({
        filePath: line.slice("*** Delete File: ".length).trim(),
        operation: "delete",
        diffLines: [],
        stats: { added: 0, removed: 0 },
      });
      continue;
    }
    if (!current) {
      continue;
    }
    if (line.startsWith("*** Move to: ")) {
      current.movedTo = line.slice("*** Move to: ".length).trim();
      continue;
    }
    if (line === "*** End of File" || line.startsWith("@@") || line.startsWith("--- ") || line.startsWith("+++ ")) {
      continue;
    }
    const prefix = line[0];
    if (prefix === "+" || prefix === "-" || prefix === " ") {
      current.rawLines.push(line);
    }
  }

  flushCurrent();
  return fileDiffs;
}

function buildApplyPatchFileDiff(current: {
  filePath: string;
  operation: ApplyPatchFileDiff["operation"];
  movedTo?: string;
  rawLines: string[];
}): ApplyPatchFileDiff {
  const diffLines: DiffLine[] = [];
  let oldLineNum = 1;
  let newLineNum = 1;

  for (const line of current.rawLines) {
    const prefix = line[0];
    const text = line.slice(1);
    if (prefix === "+") {
      diffLines.push({ type: "insert", text, newLineNum: newLineNum++ });
    } else if (prefix === "-") {
      diffLines.push({ type: "delete", text, oldLineNum: oldLineNum++ });
    } else {
      diffLines.push({ type: "equal", text, oldLineNum: oldLineNum++, newLineNum: newLineNum++ });
    }
  }

  const result: ApplyPatchFileDiff = {
    filePath: current.filePath,
    operation: current.operation,
    diffLines,
    stats: countLineChanges(diffLines),
  };
  if (current.movedTo) {
    result.movedTo = current.movedTo;
  }
  return result;
}

function addedContentFromDiff(diff: ApplyPatchFileDiff, patchText: string): string {
  const content = diff.diffLines
    .filter((line) => line.type !== "delete")
    .map((line) => line.text)
    .join("\n");
  if (content) {
    return content;
  }

  const lines = patchText.split(/\r?\n/);
  const addFileIndex = lines.findIndex((line) => line === `*** Add File: ${diff.filePath}`);
  if (addFileIndex < 0) {
    return "";
  }
  const body: string[] = [];
  for (const line of lines.slice(addFileIndex + 1)) {
    if (line.startsWith("*** ")) {
      break;
    }
    if (line.startsWith("+")) {
      body.push(line.slice(1));
    }
  }
  return body.join("\n");
}

function getSafeToolPath(toolCall: NovelForgeToolCall): string {
  const filePath = stringInput(toolCall, "file_path");
  const safePath = safeVaultPath(filePath);
  if (!safePath) {
    throw new Error(`Invalid vault path: ${filePath}`);
  }
  return safePath;
}

function stringInput(toolCall: NovelForgeToolCall, key: string): string {
  const value = toolCall.input[key];
  if (typeof value !== "string") {
    throw new Error(`${toolCall.name} tool is missing ${key}.`);
  }
  return value;
}

function getFile(app: App, path: string): TFile | null {
  const target = app.vault.getAbstractFileByPath(path);
  return target instanceof TFile ? target : null;
}

async function ensureParentFolders(app: App, filePath: string) {
  const parts = filePath.split("/");
  parts.pop();
  if (parts.length > 0) {
    await ensureFolder(app, parts.join("/"));
  }
}

async function ensureFolder(app: App, folderPath: string) {
  const parts = normalizePath(folderPath).split("/").filter(Boolean);
  let current = "";
  for (const part of parts) {
    current = current ? `${current}/${part}` : part;
    if (!app.vault.getAbstractFileByPath(current)) {
      await app.vault.createFolder(current);
    }
  }
}

function safeVaultPath(path: string): string | null {
  const normalized = normalizePath(path.trim());
  if (!normalized || normalized.startsWith("/") || normalized.startsWith(".") || normalized.includes("../")) {
    return null;
  }
  if (normalized.split("/").some((part) => part === ".." || part === "")) {
    return null;
  }
  return normalized;
}
