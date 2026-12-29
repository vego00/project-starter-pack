import { useSyncExternalStore } from "react";

export type ByokProvider = "gemini" | "openai" | "openrouter" | "exaone";

export interface LlmSettings {
  provider: ByokProvider;
  model: string;
  designModel: string;
  apiKey: string;
  persist: "session" | "local";
}

const STORAGE_KEY = "starter-pack:llm-settings:v1";
const PROVIDERS = new Set<string>(["gemini", "openai", "openrouter", "exaone"]);

let cached: LlmSettings | null | undefined;
const listeners = new Set<() => void>();

function notify() {
  for (const listener of listeners) listener();
}

function parse(raw: string | null, persist: "session" | "local"): LlmSettings | null {
  if (!raw) return null;
  try {
    const data = JSON.parse(raw) as Record<string, unknown>;
    const provider = typeof data.provider === "string" ? data.provider : "";
    const model = typeof data.model === "string" ? data.model.trim() : "";
    const apiKey = typeof data.apiKey === "string" ? data.apiKey.trim() : "";
    const designModel = typeof data.designModel === "string" ? data.designModel.trim() : "";
    if (!PROVIDERS.has(provider) || !model || !apiKey) return null;
    return {
      provider: provider as ByokProvider,
      model,
      designModel,
      apiKey,
      persist,
    };
  } catch {
    return null;
  }
}

export function loadLlmSettings(): LlmSettings | null {
  if (cached !== undefined) return cached;
  try {
    const fromSession = parse(sessionStorage.getItem(STORAGE_KEY), "session");
    if (fromSession) {
      cached = fromSession;
      return cached;
    }
    const fromLocal = parse(localStorage.getItem(STORAGE_KEY), "local");
    cached = fromLocal;
    return cached;
  } catch {
    cached = null;
    return null;
  }
}

export function saveLlmSettings(settings: LlmSettings): void {
  const normalized: LlmSettings = {
    provider: settings.provider,
    model: settings.model.trim(),
    designModel: settings.designModel.trim(),
    apiKey: settings.apiKey.trim(),
    persist: settings.persist,
  };
  const payload = JSON.stringify({
    provider: normalized.provider,
    model: normalized.model,
    designModel: normalized.designModel,
    apiKey: normalized.apiKey,
  });
  try {
    if (normalized.persist === "local") {
      localStorage.setItem(STORAGE_KEY, payload);
      sessionStorage.removeItem(STORAGE_KEY);
    } else {
      sessionStorage.setItem(STORAGE_KEY, payload);
      localStorage.removeItem(STORAGE_KEY);
    }
  } catch {
    // Keep in memory for this session even if browser storage is unavailable.
  }
  cached = normalized;
  notify();
}

export function clearLlmSettings(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY);
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Ignore storage errors.
  }
  cached = null;
  notify();
}

export function resetLlmSettingsCache(): void {
  cached = undefined;
}

export function llmHeadersFor(
  settings: Pick<LlmSettings, "provider" | "model" | "designModel" | "apiKey"> | null,
): Record<string, string> {
  if (!settings) return {};
  const model = settings.model.trim();
  const apiKey = settings.apiKey.trim();
  if (!model || !apiKey) return {};
  const headers: Record<string, string> = {
    "X-LLM-Provider": settings.provider,
    "X-LLM-Model": model,
    "X-LLM-Api-Key": apiKey,
  };
  const designModel = settings.designModel.trim();
  if (designModel) headers["X-LLM-Design-Model"] = designModel;
  return headers;
}

export function getLlmHeaders(): Record<string, string> {
  return llmHeadersFor(loadLlmSettings());
}

export function useLlmSettings(): LlmSettings | null {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => loadLlmSettings(),
  );
}
