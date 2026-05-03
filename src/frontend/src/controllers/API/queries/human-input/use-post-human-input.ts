import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

interface IPostHumanInput {
  token: string;
  value: string;
  /**
   * Reserved for Phase 2 (file uploads with the response). The backend
   * accepts the field today but ignores it.
   */
  files?: string[];
}

interface PostHumanInputResponse {
  token: string;
  vertex_id: string;
  submitted_at: string;
}

/**
 * Mutation hook for POST /api/v1/human_input/{token} — submits the user's
 * response to a paused HumanInput vertex.
 *
 * The mutation resolves on a 200 response. The actual store update (clearing
 * the prompt UI) is driven by the `human_input_received` SSE event handled
 * in buildUtils.ts, NOT by this hook's onSuccess. This avoids a flicker
 * race; see flowStore.submitHumanInput for the full reasoning.
 *
 * Errors:
 *   - 404: token not found, expired, or already submitted
 *   - 403: not the run owner, or the flow is PUBLIC
 *   - 503: human-input service is not registered (lfx-standalone runtime)
 */
export const usePostHumanInput: useMutationFunctionType<
  undefined,
  IPostHumanInput,
  PostHumanInputResponse
> = (options) => {
  const { mutate } = UseRequestProcessor();

  const postHumanInputFn = async (
    payload: IPostHumanInput,
  ): Promise<PostHumanInputResponse> => {
    const body: { value: string; files?: string[] } = { value: payload.value };
    if (payload.files !== undefined) body.files = payload.files;

    const res = await api.post<PostHumanInputResponse>(
      `${getURL("HUMAN_INPUT")}/${payload.token}`,
      body,
    );
    return res.data;
  };

  return mutate(["usePostHumanInput"], postHumanInputFn, options);
};
