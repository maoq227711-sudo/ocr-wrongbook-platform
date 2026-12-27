import { describe, expect, it } from "vitest";
import { restoreBubblesFromSnapshot, shouldCommitSessionResponse } from "../../components/agent/agentConfig";
import type { AgentMemorySnapshot } from "../../types";

describe("agent session card restore & race guard", () => {
  it("restores persisted question_cards and display_mode from memory snapshot", () => {
    const snap: AgentMemorySnapshot = {
      session_id: "sess-1",
      exists: true,
      turn_count: 1,
      entities: {},
      history: [
        { role: "user", content: "看最新带图错题" },
        {
          role: "assistant",
          content: "为你找到 1 道错题",
          display_mode: "cards_only",
          question_cards: [
            {
              question_id: 42,
              subject: "高等数学",
              question_type: "calculation",
              stem_text: "求极限",
              stem_preview: "求极限",
              answer_text: "1",
              error_reason: "concept_unclear",
              source_img_url: "/api/v1/files/crops/demo.png?sig=abc",
              has_image: true,
              is_due_now: false,
              wrong_count: 2,
              mastery_level: 2,
              tags: ["极限"],
              relation: "vector_hit",
            },
          ],
        },
      ],
    };

    const bubbles = restoreBubblesFromSnapshot("sess-1", snap);
    expect(bubbles).toHaveLength(2);
    expect(bubbles[1].meta?.display_mode).toBe("cards_only");
    expect(bubbles[1].meta?.question_cards).toHaveLength(1);
    expect(bubbles[1].meta?.question_cards?.[0].question_id).toBe(42);
  });

  it("rejects stale responses when activeSessionId has switched", () => {
    expect(shouldCommitSessionResponse("sess-old", "sess-new")).toBe(false);
    expect(shouldCommitSessionResponse("sess-same", "sess-same")).toBe(true);
  });
});
