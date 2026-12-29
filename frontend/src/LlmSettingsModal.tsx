import { useEffect, useState } from "react";
import { ApiError, getLlmProviders, testLlmConnection } from "./api";
import type { LlmProviderInfo } from "./api";
import {
  clearLlmSettings,
  loadLlmSettings,
  saveLlmSettings,
} from "./llmSettings";
import type { ByokProvider } from "./llmSettings";

const FALLBACK_PROVIDERS: LlmProviderInfo[] = [
  {
    id: "gemini",
    label: "Google Gemini",
    recommended_models: ["gemini-4-hydrogen", "gemini-3.5-flash-lite"],
    note: "",
  },
  {
    id: "openai",
    label: "OpenAI",
    recommended_models: ["gpt-6.2-astra", "gpt-6-luna"],
    note: "",
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    recommended_models: ["openrouter/auto"],
    note: "",
  },
  {
    id: "exaone",
    label: "LG K-EXAONE",
    recommended_models: ["k-exaone_v2.5"],
    note: "",
  },
];

interface Props {
  onClose: () => void;
}

export function LlmSettingsModal({ onClose }: Props) {
  const existing = loadLlmSettings();
  const [providers, setProviders] =
    useState<LlmProviderInfo[]>(FALLBACK_PROVIDERS);
  const [serverConfigured, setServerConfigured] = useState<boolean | null>(
    null,
  );
  const [provider, setProvider] = useState<ByokProvider>(
    existing?.provider ?? "gemini",
  );
  const [model, setModel] = useState(
    existing?.model ?? FALLBACK_PROVIDERS[0].recommended_models[0],
  );
  const [designModel, setDesignModel] = useState(existing?.designModel ?? "");
  const [apiKey, setApiKey] = useState(existing?.apiKey ?? "");
  const [showKey, setShowKey] = useState(false);
  const [persist, setPersist] = useState<"session" | "local">(
    existing?.persist ?? "session",
  );
  const [testing, setTesting] = useState(false);
  const [status, setStatus] = useState<{
    kind: "ok" | "error";
    text: string;
  } | null>(null);

  useEffect(() => {
    let active = true;
    void getLlmProviders()
      .then((res) => {
        if (!active) return;
        if (res.providers.length > 0) setProviders(res.providers);
        setServerConfigured(res.server_default_configured);
      })
      .catch(() => {
        // Keep static fallback list when provider metadata cannot be loaded.
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const activeProvider =
    providers.find((item) => item.id === provider) ?? providers[0];

  function handleProviderChange(next: ByokProvider) {
    setProvider(next);
    setStatus(null);
    const info = providers.find((item) => item.id === next);
    if (info && info.recommended_models.length > 0) {
      setModel(info.recommended_models[0]);
    }
  }

  const canSubmit = model.trim().length > 0 && apiKey.trim().length > 0;

  async function handleTest() {
    if (!canSubmit || testing) return;
    setTesting(true);
    setStatus(null);
    try {
      const result = await testLlmConnection({
        provider,
        model: model.trim(),
        designModel: designModel.trim(),
        apiKey: apiKey.trim(),
      });
      setStatus({
        kind: "ok",
        text: `연결 확인 완료 (${result.model_id})`,
      });
    } catch (failure) {
      const text =
        failure instanceof ApiError
          ? failure.message
          : "모델 연결 확인에 실패했어요. 키와 모델 ID를 확인해 주세요.";
      setStatus({ kind: "error", text });
    } finally {
      setTesting(false);
    }
  }

  function handleSave(event: React.FormEvent) {
    event.preventDefault();
    if (!canSubmit) {
      setStatus({
        kind: "error",
        text: "모델 ID와 API 키를 모두 입력해 주세요.",
      });
      return;
    }
    saveLlmSettings({
      provider,
      model: model.trim(),
      designModel: designModel.trim(),
      apiKey: apiKey.trim(),
      persist,
    });
    onClose();
  }

  function handleClear() {
    clearLlmSettings();
    onClose();
  }

  return (
    <div
      className="llm-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="llm-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="llm-settings-title"
      >
        <div className="llm-header">
          <h2 id="llm-settings-title">내 API 키 · 모델 설정</h2>
          <button
            type="button"
            className="quiet"
            onClick={onClose}
            aria-label="닫기"
          >
            닫기
          </button>
        </div>
        <p className="muted llm-desc">
          본인 API 키와 모델을 입력하면 개인 계정으로 설명·질문·설계 생성을 바로
          실행할 수 있어요. API 키는 서버 DB와 로그에 저장하지 않고 요청 시에만
          전달해요.
          {serverConfigured === false &&
            " 현재 서버에는 기본 모델 키가 설정되어 있지 않아 내 키를 넣어야 실제 모델이 동작해요."}
        </p>

        <form onSubmit={handleSave} className="llm-form">
          <div className="llm-field">
            <label htmlFor="llm-provider">제공자</label>
            <select
              id="llm-provider"
              value={provider}
              onChange={(event) =>
                handleProviderChange(event.target.value as ByokProvider)
              }
            >
              {providers.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
            {activeProvider?.note && (
              <p className="muted llm-hint">{activeProvider.note}</p>
            )}
          </div>

          <div className="llm-field">
            <label htmlFor="llm-model">모델 ID</label>
            <input
              id="llm-model"
              type="text"
              value={model}
              onChange={(event) => {
                setModel(event.target.value);
                setStatus(null);
              }}
              placeholder="예: gemini-4-hydrogen 또는 gpt-6.2-astra"
              autoComplete="off"
            />
            {activeProvider && activeProvider.recommended_models.length > 0 && (
              <div className="llm-chips" aria-label="추천 모델">
                {activeProvider.recommended_models.map((rec) => (
                  <button
                    key={rec}
                    type="button"
                    className={`quiet llm-chip${model === rec ? " is-selected" : ""}`}
                    onClick={() => {
                      setModel(rec);
                      setStatus(null);
                    }}
                  >
                    {rec}
                  </button>
                ))}
              </div>
            )}
          </div>

          <div className="llm-field">
            <label htmlFor="llm-design-model">
              설계 전용 모델 ID (선택 · 비우면 위 모델 사용)
            </label>
            <input
              id="llm-design-model"
              type="text"
              value={designModel}
              onChange={(event) => setDesignModel(event.target.value)}
              placeholder="선택 사항"
              autoComplete="off"
            />
          </div>

          <div className="llm-field">
            <label htmlFor="llm-api-key">API 키</label>
            <div className="llm-key-row">
              <input
                id="llm-api-key"
                type={showKey ? "text" : "password"}
                value={apiKey}
                onChange={(event) => {
                  setApiKey(event.target.value);
                  setStatus(null);
                }}
                placeholder="본인 API 키를 입력하세요"
                autoComplete="off"
                spellCheck={false}
              />
              <button
                type="button"
                className="quiet"
                onClick={() => setShowKey((prev) => !prev)}
              >
                {showKey ? "숨기기" : "보기"}
              </button>
            </div>
          </div>

          <fieldset className="llm-storage">
            <legend>키 보관 위치 (브라우저 전용)</legend>
            <label>
              <input
                type="radio"
                name="llm-persist"
                value="session"
                checked={persist === "session"}
                onChange={() => setPersist("session")}
              />
              현재 탭에서만 유지 (탭을 닫으면 삭제 · 권장)
            </label>
            <label>
              <input
                type="radio"
                name="llm-persist"
                value="local"
                checked={persist === "local"}
                onChange={() => setPersist("local")}
              />
              이 브라우저에 계속 기억 (개인 PC에서만 사용)
            </label>
          </fieldset>

          {status && (
            <p
              className={`llm-status ${status.kind === "error" ? "is-error" : "is-ok"}`}
              role="status"
            >
              {status.text}
            </p>
          )}

          <div className="llm-actions">
            <button
              type="button"
              onClick={() => void handleTest()}
              disabled={!canSubmit || testing}
            >
              {testing ? "연결 확인 중…" : "연결 확인"}
            </button>
            <button type="submit" className="primary" disabled={!canSubmit}>
              적용
            </button>
            {existing && (
              <button type="button" className="quiet" onClick={handleClear}>
                초기화 (서버 기본값)
              </button>
            )}
          </div>
        </form>
      </div>
    </div>
  );
}
