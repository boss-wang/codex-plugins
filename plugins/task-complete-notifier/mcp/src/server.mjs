import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import {
  appendFile,
  chmod,
  mkdtemp,
  readFile,
  rm,
  stat,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, dirname, extname, join, resolve } from "node:path";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { z } from "zod/v3";

const execFileAsync = promisify(execFile);
const SERVER_VERSION = "0.3.0";
const TEMPLATE_URI = "ui://task-complete-notifier/settings-0.3.0.html";
const CATEGORIES = ["waiting", "answer", "complete"];
const CHUNK_BYTES = 256 * 1024;
const MAX_FILE_BYTES = 32 * 1024 * 1024;
const UPLOAD_TTL_MS = 10 * 60 * 1000;
const B64_MAX_LENGTH = Math.ceil(CHUNK_BYTES / 3) * 4 + 4;

const moduleDirectory = dirname(fileURLToPath(import.meta.url));
const pluginRoot = process.env.PLUGIN_ROOT
  ? resolve(process.env.PLUGIN_ROOT)
  : resolve(moduleDirectory, "../..");
const notifierScript = join(
  pluginRoot,
  "skills",
  "task-complete-notifier",
  "scripts",
  "notifier.py",
);
const widgetPath = join(pluginRoot, "mcp", "ui", "settings.html");
const uploads = new Map();

function textResult(message, structuredContent = undefined) {
  return {
    ...(structuredContent ? { structuredContent } : {}),
    content: [{ type: "text", text: message }],
  };
}

function userError(message) {
  const error = new Error(message);
  error.name = "NotifierUserError";
  return error;
}

async function runNotifier(...arguments_) {
  let stdout;
  try {
    ({ stdout } = await execFileAsync("python3", [notifierScript, ...arguments_], {
      encoding: "utf8",
      env: process.env,
      maxBuffer: 2 * 1024 * 1024,
      timeout: 35_000,
    }));
  } catch (error) {
    stdout = error?.stdout;
    if (!stdout) {
      throw userError(error?.stderr?.trim() || error?.message || "提示音操作失败。");
    }
  }

  const lines = String(stdout).trim().split(/\r?\n/).filter(Boolean);
  const payload = lines.length ? JSON.parse(lines.at(-1)) : null;
  if (!payload || payload.ok !== true) {
    throw userError(payload?.error || "提示音操作失败。");
  }
  return payload;
}

function safeFileName(value) {
  const name = basename(String(value || "提示音.audio"))
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .trim();
  return (name || "提示音.audio").slice(0, 255);
}

function safeExtension(fileName) {
  const suffix = extname(fileName).toLowerCase();
  return /^\.[a-z0-9]{1,10}$/.test(suffix) ? suffix : ".audio";
}

function decodeChunk(value) {
  if (
    typeof value !== "string" ||
    value.length === 0 ||
    value.length > B64_MAX_LENGTH ||
    value.length % 4 !== 0 ||
    !/^[A-Za-z0-9+/]*={0,2}$/.test(value)
  ) {
    throw userError("音频分块格式无效，请重新选择文件。");
  }
  const buffer = Buffer.from(value, "base64");
  if (buffer.length === 0 || buffer.length > CHUNK_BYTES || buffer.toString("base64") !== value) {
    throw userError("音频分块格式无效，请重新选择文件。");
  }
  return buffer;
}

async function removeUpload(uploadId) {
  const session = uploads.get(uploadId);
  if (!session) return;
  uploads.delete(uploadId);
  await rm(session.directory, { recursive: true, force: true }).catch(() => {});
}

async function cleanupExpiredUploads() {
  const cutoff = Date.now() - UPLOAD_TTL_MS;
  await Promise.all(
    [...uploads.entries()]
      .filter(([, session]) => session.updatedAt < cutoff)
      .map(([uploadId]) => removeUpload(uploadId)),
  );
}

function requireUpload(uploadId) {
  const session = uploads.get(uploadId);
  if (!session) {
    throw userError("上传会话不存在或已过期，请重新选择音频。");
  }
  if (Date.now() - session.updatedAt > UPLOAD_TTL_MS) {
    void removeUpload(uploadId);
    throw userError("上传会话已过期，请重新选择音频。");
  }
  if (session.busy) {
    throw userError("该音频正在处理中，请稍候。");
  }
  return session;
}

const server = new McpServer(
  { name: "task-complete-notifier", version: SERVER_VERSION },
  {
    capabilities: { tools: {}, resources: {} },
    instructions: "Open the notification sound settings UI when the user asks to configure task sounds.",
  },
);

server.registerResource("notification-sound-settings", TEMPLATE_URI, {}, async () => ({
  contents: [
    {
      uri: TEMPLATE_URI,
      mimeType: "text/html;profile=mcp-app",
      text: await readFile(widgetPath, "utf8"),
      _meta: {
        ui: {
          prefersBorder: true,
          csp: { connectDomains: [], resourceDomains: [] },
        },
      },
    },
  ],
}));

server.registerTool(
  "open_notification_sound_settings",
  {
    title: "打开提示音设置",
    description: "打开任务完成提示音的可视化设置卡片，用于选择、试听或恢复三类提示音。",
    inputSchema: {},
    outputSchema: {
      ok: z.boolean(),
      settings: z.array(z.object({
        category: z.enum(CATEGORIES),
        label: z.string(),
        source: z.enum(["default", "custom"]),
        file_name: z.string(),
        duration_seconds: z.number().nullable(),
        default_file_name: z.string(),
      })),
      limits: z.object({
        max_duration_seconds: z.number(),
        max_file_bytes: z.number().int(),
      }),
      preferences: z.object({
        notify_terminal_permissions: z.boolean(),
      }),
    },
    annotations: {
      readOnlyHint: true,
      openWorldHint: false,
      destructiveHint: false,
    },
    _meta: {
      ui: { resourceUri: TEMPLATE_URI },
      "openai/outputTemplate": TEMPLATE_URI,
      "openai/toolInvocation/invoking": "正在读取提示音设置…",
      "openai/toolInvocation/invoked": "提示音设置已打开",
    },
  },
  async () => {
    const snapshot = await runNotifier("status-json");
    return textResult("已打开任务完成提示音设置。", snapshot);
  },
);

const appOnlyMeta = { ui: { visibility: ["app"] } };

server.registerTool(
  "get_notification_sound_settings",
  {
    title: "读取提示音设置",
    description: "由提示音设置界面读取本机保存的权威设置快照。",
    inputSchema: {},
    annotations: { readOnlyHint: true, openWorldHint: false, destructiveHint: false },
    _meta: appOnlyMeta,
  },
  async () => {
    const snapshot = await runNotifier("status-json");
    return textResult("当前提示音设置已加载。", snapshot);
  },
);

server.registerTool(
  "begin_local_audio_upload",
  {
    title: "开始本地音频传输",
    description: "由提示音设置界面开始本地音频分块传输。",
    inputSchema: {
      category: z.enum(CATEGORIES),
      file_name: z.string().min(1).max(255),
      total_bytes: z.number().int().positive().max(MAX_FILE_BYTES),
    },
    annotations: { readOnlyHint: false, openWorldHint: false, destructiveHint: false },
    _meta: appOnlyMeta,
  },
  async ({ category, file_name: fileName, total_bytes: totalBytes }) => {
    await cleanupExpiredUploads();
    const uploadId = randomBytes(18).toString("hex");
    const safeName = safeFileName(fileName);
    const directory = await mkdtemp(join(tmpdir(), "task-complete-notifier-"));
    await chmod(directory, 0o700);
    const filePath = join(directory, `upload${safeExtension(safeName)}`);
    await appendFile(filePath, Buffer.alloc(0), { mode: 0o600, flag: "wx" });
    uploads.set(uploadId, {
      category,
      fileName: safeName,
      totalBytes,
      receivedBytes: 0,
      directory,
      filePath,
      updatedAt: Date.now(),
      busy: false,
    });
    return textResult("已开始本地音频传输。", {
      ok: true,
      upload_id: uploadId,
      chunk_bytes: CHUNK_BYTES,
      next_offset: 0,
    });
  },
);

server.registerTool(
  "append_local_audio_chunk",
  {
    title: "写入本地音频分块",
    description: "由提示音设置界面顺序写入一个本地音频分块。",
    inputSchema: {
      upload_id: z.string().length(36),
      offset: z.number().int().nonnegative().max(MAX_FILE_BYTES),
      data_base64: z.string().min(4).max(B64_MAX_LENGTH),
    },
    annotations: { readOnlyHint: false, openWorldHint: false, destructiveHint: false },
    _meta: appOnlyMeta,
  },
  async ({ upload_id: uploadId, offset, data_base64: dataBase64 }) => {
    const session = requireUpload(uploadId);
    session.busy = true;
    try {
      if (offset !== session.receivedBytes) {
        throw userError("音频分块顺序不正确，请重新选择文件。");
      }
      const chunk = decodeChunk(dataBase64);
      if (session.receivedBytes + chunk.length > session.totalBytes) {
        throw userError("收到的音频数据超过文件大小，请重新选择文件。");
      }
      await appendFile(session.filePath, chunk, { flag: "a" });
      session.receivedBytes += chunk.length;
      session.updatedAt = Date.now();
      return textResult("音频分块已写入。", {
        ok: true,
        next_offset: session.receivedBytes,
        total_bytes: session.totalBytes,
      });
    } finally {
      session.busy = false;
    }
  },
);

server.registerTool(
  "commit_local_audio_upload",
  {
    title: "保存本地提示音",
    description: "由提示音设置界面校验并保存已完成传输的本地提示音。",
    inputSchema: { upload_id: z.string().length(36) },
    annotations: { readOnlyHint: false, openWorldHint: false, destructiveHint: false },
    _meta: appOnlyMeta,
  },
  async ({ upload_id: uploadId }) => {
    const session = requireUpload(uploadId);
    session.busy = true;
    try {
      const details = await stat(session.filePath);
      if (session.receivedBytes !== session.totalBytes || details.size !== session.totalBytes) {
        throw userError("音频尚未传输完整，请重新选择文件。");
      }
      const snapshot = await runNotifier(
        "set-json",
        session.category,
        session.filePath,
        session.fileName,
      );
      return textResult(snapshot.message, snapshot);
    } finally {
      session.busy = false;
      await removeUpload(uploadId);
    }
  },
);

server.registerTool(
  "cancel_local_audio_upload",
  {
    title: "取消本地音频传输",
    description: "由提示音设置界面取消本地音频传输并清理临时文件。",
    inputSchema: { upload_id: z.string().length(36) },
    annotations: { readOnlyHint: false, openWorldHint: false, destructiveHint: false },
    _meta: appOnlyMeta,
  },
  async ({ upload_id: uploadId }) => {
    await removeUpload(uploadId);
    return textResult("已取消音频选择，现有设置未改变。", { ok: true });
  },
);

server.registerTool(
  "preview_notification_sound",
  {
    title: "试听提示音",
    description: "由提示音设置界面试听单类或全部提示音。",
    inputSchema: { target: z.enum([...CATEGORIES, "all"]) },
    annotations: { readOnlyHint: true, openWorldHint: false, destructiveHint: false },
    _meta: appOnlyMeta,
  },
  async ({ target }) => {
    const snapshot = await runNotifier("test-json", target);
    return textResult(snapshot.message, snapshot);
  },
);

server.registerTool(
  "reset_notification_sound",
  {
    title: "恢复默认提示音",
    description: "由提示音设置界面恢复单类或全部内置默认提示音。",
    inputSchema: { target: z.enum([...CATEGORIES, "all"]) },
    annotations: { readOnlyHint: false, openWorldHint: false, destructiveHint: true },
    _meta: appOnlyMeta,
  },
  async ({ target }) => {
    const snapshot = await runNotifier("reset-json", target);
    return textResult(snapshot.message, snapshot);
  },
);

server.registerTool(
  "update_notification_preferences",
  {
    title: "更新提醒偏好",
    description: "由提示音设置界面更新终端授权提醒偏好。",
    inputSchema: { notify_terminal_permissions: z.boolean() },
    annotations: { readOnlyHint: false, openWorldHint: false, destructiveHint: false },
    _meta: appOnlyMeta,
  },
  async ({ notify_terminal_permissions: notifyTerminalPermissions }) => {
    const snapshot = await runNotifier(
      "set-preference-json",
      "notify_terminal_permissions",
      String(notifyTerminalPermissions),
    );
    return textResult(snapshot.message, snapshot);
  },
);

const cleanupTimer = setInterval(() => void cleanupExpiredUploads(), 60_000);
cleanupTimer.unref();

for (const signal of ["SIGINT", "SIGTERM"]) {
  process.once(signal, async () => {
    clearInterval(cleanupTimer);
    await Promise.all([...uploads.keys()].map((uploadId) => removeUpload(uploadId)));
    process.exit(0);
  });
}

await server.connect(new StdioServerTransport());
