// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../src/App";
import {
  clearLlmSettings,
  getLlmHeaders,
  loadLlmSettings,
  resetLlmSettingsCache,
  saveLlmSettings,
} from "../src/llmSettings";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("personal BYOK settings", () => {
  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    resetLlmSettingsCache();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    sessionStorage.clear();
    localStorage.clear();
    resetLlmSettingsCache();
  });

  it("defaults to sessionStorage and switches cleanly to localStorage when opted in", () => {
    saveLlmSettings({
      provider: "openai",
      model: "gpt-6.2-astra",
      designModel: "",
      apiKey: "sk-session-key",
      persist: "session",
    });

    expect(sessionStorage.getItem("starter-pack:llm-settings:v1")).toContain(
      "sk-session-key",
    );
    expect(localStorage.getItem("starter-pack:llm-settings:v1")).toBeNull();
    expect(getLlmHeaders()).toEqual({
      "X-LLM-Provider": "openai",
      "X-LLM-Model": "gpt-6.2-astra",
      "X-LLM-Api-Key": "sk-session-key",
    });

    saveLlmSettings({
      provider: "openrouter",
      model: "openrouter/auto",
      designModel: "anthropic/claude-sonnet",
      apiKey: "sk-local-key",
      persist: "local",
    });

    expect(sessionStorage.getItem("starter-pack:llm-settings:v1")).toBeNull();
    expect(localStorage.getItem("starter-pack:llm-settings:v1")).toContain(
      "sk-local-key",
    );
    resetLlmSettingsCache();
    expect(loadLlmSettings()?.persist).toBe("local");
    expect(getLlmHeaders()["X-LLM-Design-Model"]).toBe(
      "anthropic/claude-sonnet",
    );

    clearLlmSettings();
    expect(getLlmHeaders()).toEqual({});
  });

  it("opens the BYOK dialog from the topbar, tests connection, saves, and attaches headers", async () => {
    const user = userEvent.setup();
    const seenCalls: Array<{ url: string; headers: Headers }> = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      seenCalls.push({ url, headers: new Headers(init?.headers) });
      if (url === "/api/v1/blueprint/examples") return jsonResponse([]);
      if (url === "/api/v1/llm/providers") {
        return jsonResponse({
          providers: [
            {
              id: "gemini",
              label: "Google Gemini",
              recommended_models: ["gemini-4-hydrogen"],
              note: "",
            },
            {
              id: "openai",
              label: "OpenAI",
              recommended_models: ["gpt-6.2-astra", "gpt-6-luna"],
              note: "",
            },
          ],
          server_default_configured: false,
        });
      }
      if (url === "/api/v1/llm/test") {
        return jsonResponse({
          ok: true,
          provider: "openai",
          model_id: "gpt-6.2-astra",
        });
      }
      return jsonResponse({ error: { code: "not_found", message: "none" } }, 404);
    });

    render(<App />);
    const trigger = screen.getByRole("button", { name: "API 키 설정" });
    await user.click(trigger);

    const dialog = screen.getByRole("dialog", { name: "내 API 키 · 모델 설정" });
    expect(dialog).toBeInTheDocument();

    await waitFor(() =>
      expect(screen.getByRole("option", { name: "OpenAI" })).toBeInTheDocument(),
    );
    await user.selectOptions(screen.getByLabelText("제공자"), "openai");
    expect(screen.getByLabelText("모델 ID")).toHaveValue("gpt-6.2-astra");

    await user.type(screen.getByLabelText("API 키"), "sk-my-personal-key");
    await user.click(screen.getByRole("button", { name: "연결 확인" }));

    await waitFor(() =>
      expect(within(dialog).getByRole("status")).toHaveTextContent(
        "연결 확인 완료 (gpt-6.2-astra)",
      ),
    );
    const testCall = seenCalls.find((c) => c.url === "/api/v1/llm/test");
    expect(testCall?.headers.get("X-LLM-Provider")).toBe("openai");
    expect(testCall?.headers.get("X-LLM-Api-Key")).toBe("sk-my-personal-key");

    await user.click(screen.getByRole("button", { name: "적용" }));
    expect(
      screen.queryByRole("dialog", { name: "내 API 키 · 모델 설정" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "내 모델 · gpt-6.2-astra" }),
    ).toBeInTheDocument();
  });
});
