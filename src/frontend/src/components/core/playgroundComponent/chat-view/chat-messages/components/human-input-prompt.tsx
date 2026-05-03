import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { usePostHumanInput } from "@/controllers/API/queries/human-input";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import type { HumanInputPrompt as HumanInputPromptType } from "@/types/zustand/flow";
import { cn } from "@/utils/utils";

interface HumanInputPromptProps {
  prompt: HumanInputPromptType;
  /**
   * If true, render in a tighter inline layout (chat-view). Default true.
   * Future call sites might use the same component in a different surface.
   */
  inline?: boolean;
}

/**
 * Renders the inline prompt UI for a paused HumanInput vertex.
 *
 * Two response_kinds are supported in v1:
 *   - "text": a text input + Send button
 *   - "approve_deny": Approve / Deny buttons (no free-form input)
 *
 * The component does NOT clear `pendingHumanInputs` itself on success — the
 * SSE `human_input_received` event handled in buildUtils.ts is the single
 * source of truth for clearance, which prevents flicker when the network
 * round-trip beats or follows the SSE delivery.
 */
export const HumanInputPrompt = ({
  prompt,
  inline = true,
}: HumanInputPromptProps) => {
  const { t } = useTranslation();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const submitHumanInputAction = useFlowStore(
    (state) => state.submitHumanInput,
  );
  const [textValue, setTextValue] = useState("");

  const submitMutation = usePostHumanInput({
    onError: (error: any) => {
      const status = error?.response?.status;
      const detail = error?.response?.data?.detail ?? error?.message;
      let title = t("playground.humanInput.errorGeneric", {
        defaultValue: "Could not submit response",
      });
      if (status === 404) {
        title = t("playground.humanInput.errorExpired", {
          defaultValue: "This prompt is no longer accepting responses",
        });
      } else if (status === 403) {
        title = t("playground.humanInput.errorForbidden", {
          defaultValue: "You are not authorized to respond to this prompt",
        });
      }
      setErrorData({
        title,
        list: detail ? [String(detail)] : undefined,
      });
    },
  });

  const isPending = submitMutation.isPending;

  const submitValue = useCallback(
    (value: string) => {
      // Use the mutation hook (gives us isPending) for UX, but the underlying
      // wire call is identical to flowStore.submitHumanInput. We pick the
      // hook here because it owns the loading state.
      void submitHumanInputAction; // suppress unused-import warning; see comment
      submitMutation.mutate({ token: prompt.token, value });
    },
    [prompt.token, submitMutation, submitHumanInputAction],
  );

  const onTextSubmit = useCallback(() => {
    const trimmed = textValue.trim();
    if (!trimmed || isPending) return;
    submitValue(trimmed);
  }, [textValue, isPending, submitValue]);

  return (
    <div
      className={cn(
        "flex flex-col gap-3 rounded-md border border-amber-300 bg-amber-50 dark:bg-amber-950/30 dark:border-amber-700/60 p-4",
        inline ? "mx-2 my-2" : "",
      )}
      data-testid="human-input-prompt"
      data-token={prompt.token}
    >
      <div className="flex items-start gap-2">
        <ForwardedIconComponent
          name="user-check"
          aria-hidden
          className="mt-0.5 shrink-0 text-amber-600 dark:text-amber-400"
        />
        <div className="flex-1 text-sm text-foreground whitespace-pre-wrap">
          {prompt.prompt ||
            t("playground.humanInput.defaultPrompt", {
              defaultValue: "Waiting on your response…",
            })}
        </div>
      </div>

      {prompt.responseKind === "text" ? (
        <form
          className="flex items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            onTextSubmit();
          }}
        >
          <Input
            value={textValue}
            onChange={(e) => setTextValue(e.target.value)}
            disabled={isPending}
            autoFocus
            placeholder={t("playground.humanInput.textPlaceholder", {
              defaultValue: "Type your response…",
            })}
            data-testid="human-input-prompt-text-input"
          />
          <Button
            type="submit"
            disabled={isPending || textValue.trim() === ""}
            data-testid="human-input-prompt-send"
          >
            {isPending
              ? t("playground.humanInput.sending", {
                  defaultValue: "Sending…",
                })
              : t("playground.humanInput.send", { defaultValue: "Send" })}
          </Button>
        </form>
      ) : (
        <div className="flex items-center gap-2">
          <Button
            variant="default"
            disabled={isPending}
            onClick={() => submitValue("approved")}
            data-testid="human-input-prompt-approve"
          >
            <ForwardedIconComponent name="check" aria-hidden />
            {t("playground.humanInput.approve", { defaultValue: "Approve" })}
          </Button>
          <Button
            variant="outline"
            disabled={isPending}
            onClick={() => submitValue("denied")}
            data-testid="human-input-prompt-deny"
          >
            <ForwardedIconComponent name="x" aria-hidden />
            {t("playground.humanInput.deny", { defaultValue: "Deny" })}
          </Button>
        </div>
      )}
    </div>
  );
};

/**
 * Container that subscribes to `pendingHumanInputs` and renders one
 * `HumanInputPrompt` per pending entry. Returns null when there are none.
 */
export const HumanInputPromptList = () => {
  const pending = useFlowStore((state) => state.pendingHumanInputs);
  const tokens = Object.keys(pending);
  if (tokens.length === 0) return null;
  return (
    <>
      {tokens.map((token) => (
        <HumanInputPrompt key={token} prompt={pending[token]} />
      ))}
    </>
  );
};
