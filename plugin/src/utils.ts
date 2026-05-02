import { Editor } from "obsidian";

import { CursorPosition, TextRange } from "./types";

export function getNearbyText(editor: Editor, radius: number): string {
  const cursor = editor.getCursor();
  const start = Math.max(0, cursor.line - radius);
  const end = Math.min(editor.lineCount() - 1, cursor.line + radius);
  const lines: string[] = [];
  for (let line = start; line <= end; line += 1) {
    lines.push(editor.getLine(line));
  }
  return lines.join("\n");
}

export function normalizeRange(start: CursorPosition, end: CursorPosition): TextRange {
  if (start.line < end.line || (start.line === end.line && start.ch <= end.ch)) {
    return { start, end };
  }
  return { start: end, end: start };
}

export function applyUniqueTextReplacement(editor: Editor, oldText: string, newText: string): boolean {
  const fullText = editor.getValue();
  const first = fullText.indexOf(oldText);
  if (first < 0 || fullText.indexOf(oldText, first + oldText.length) >= 0) {
    return false;
  }
  const start = offsetToPosition(fullText, first);
  const end = offsetToPosition(fullText, first + oldText.length);
  editor.replaceRange(newText, start, end);
  return true;
}

export function offsetToPosition(text: string, offset: number): CursorPosition {
  const before = text.slice(0, offset);
  const lines = before.split("\n");
  return {
    line: lines.length - 1,
    ch: lines[lines.length - 1].length,
  };
}

export async function sha256(text: string): Promise<string> {
  const data = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

export function randomId(): string {
  if (crypto.randomUUID) {
    return crypto.randomUUID();
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export function trimTrailingSlash(value: string): string {
  return value.replace(/\/+$/, "");
}
