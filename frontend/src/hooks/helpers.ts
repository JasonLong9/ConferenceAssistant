import type { ProgressEvent, SavedSession } from "./types";

const SESSION_KEY = "ca.session.v1";

export function readSavedSession(): SavedSession | null {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (
      data &&
      typeof data.token === "string" &&
      data.token.trim() &&
      (data.access === "account" || data.access === "token") &&
      typeof data.authName === "string"
    ) {
      return { token: data.token, access: data.access, authName: data.authName, scoped: Boolean(data.scoped) };
    }
  } catch {
    // Ignore storage access errors in restricted browsers.
  }
  return null;
}

export function writeSavedSession(session: SavedSession | null) {
  try {
    if (session) localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    else localStorage.removeItem(SESSION_KEY);
  } catch {
    // Ignore storage quota or privacy-mode errors.
  }
}

export async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const messages: Record<number, string> = {
      401: "用户名或密码不正确，请重试",
      403: "当前账号无权执行此操作",
      404: "找不到这场会议或资料",
      413: "文件过大，请拆分后上传",
      422: "请检查会议名称、问题长度或文件格式",
      429: "操作过于频繁，请稍后重试",
    };
    throw Error(messages[response.status] || "服务暂时无法响应，请稍后重试");
  }
  return response.json();
}

export function friendly(error: unknown) {
  if (error instanceof Error && error.name === "NotAllowedError") return "请在浏览器中允许使用麦克风";
  if (error instanceof Error && error.name === "NotFoundError") return "未找到麦克风，请连接设备或改用上传资料";
  if (error instanceof Error && error.name === "NotReadableError") return "无法使用麦克风，请检查设备是否被其他应用占用";
  if (error instanceof Error && /^[\u4e00-\u9fff]/.test(error.message)) return error.message;
  return "连接未完成，请检查网络或稍后重试";
}

export async function streamProgress(
  response: Response,
  report: (event: ProgressEvent) => void,
  onAuthExpired: () => void,
) {
  if (!response.ok) await readJson(response);
  if (!response.body) throw Error("浏览器未收到进度流");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw Error("进度连接提前结束，可重连当前任务");
      buffer += value;
      let boundary: number;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const lines = buffer.slice(0, boundary).split("\n");
        const data = lines.find((line) => line.startsWith("data: "));
        buffer = buffer.slice(boundary + 2);
        if (lines.includes("event: auth-expired")) {
          onAuthExpired();
          throw Error("访问权限已失效，请重新登录后重连进度");
        }
        if (data) {
          const event: ProgressEvent = JSON.parse(data.slice(6));
          report(event);
          if (event.done) return event;
        }
      }
    }
  } finally {
    await reader.cancel();
  }
}
